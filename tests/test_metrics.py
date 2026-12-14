"""Prometheus metrics: GET /metrics for the local scraper, never for the public."""
import os
import time
from unittest.mock import patch

import pytest
from flask import Flask
from prometheus_client import CollectorRegistry, generate_latest

from expense_tracker_agent import db, fallback, metrics


def value(registry, name, labels=None):
    return registry.get_sample_value(name, labels or {})


@pytest.fixture
def reg():
    return CollectorRegistry()


@pytest.fixture
def m(reg, tmp_path):
    return metrics.Metrics(reg, backup_dir=tmp_path)


def client(m):
    server = Flask(__name__)
    metrics.init_metrics(server, m)
    return server.test_client()


def test_metrics_endpoint_serves_prometheus_text(m):
    m.chat_reply("gemini")
    response = client(m).get("/metrics")
    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    assert b'expenseai_chat_replies_total{provider="gemini"} 1.0' in response.data


def test_metrics_hidden_when_request_came_through_the_proxy(m):
    # Caddy adds X-Forwarded-For; the local scraper does not. The public must never see this.
    response = client(m).get("/metrics", headers={"X-Forwarded-For": "203.0.113.9"})
    assert response.status_code == 404
    assert b"expenseai" not in response.data


def test_provider_counter_counts_each_provider(m, reg):
    m.chat_reply("gemini")
    m.chat_reply("groq")
    m.chat_reply("groq")
    m.chat_reply("offline")
    assert value(reg, "expenseai_chat_replies_total", {"provider": "gemini"}) == 1
    assert value(reg, "expenseai_chat_replies_total", {"provider": "groq"}) == 2
    assert value(reg, "expenseai_chat_replies_total", {"provider": "offline"}) == 1


def test_unknown_provider_is_ignored_so_labels_stay_bounded_and_nothing_raises(m, reg):
    m.chat_reply("some user text")
    assert value(reg, "expenseai_chat_replies_total", {"provider": "some user text"}) is None
    assert b"some user text" not in generate_latest(reg)


def test_request_timer_records_the_route(m, reg):
    with m.timed("chat"):
        pass
    assert value(reg, "expenseai_request_seconds_count", {"route": "chat"}) == 1
    with m.timed("/anything?user=input"):     # unknown route: not timed, never raises
        pass
    assert value(reg, "expenseai_request_seconds_count", {"route": "/anything?user=input"}) is None


def test_expenses_added_counts_by_source_and_collapses_unknown_sources(m, reg):
    m.expense_added("apple_pay")
    m.expense_added("something_new")
    assert value(reg, "expenseai_expenses_added_total", {"source": "apple_pay"}) == 1
    assert value(reg, "expenseai_expenses_added_total", {"source": "other"}) == 1


def test_duplicate_counter(m, reg):
    m.duplicate_blocked()
    assert value(reg, "expenseai_duplicate_blocked_total") == 1


def test_last_backup_is_newest_expenses_backup_file_time(m, reg, tmp_path):
    old = tmp_path / "expenses_2026-12-01.db"
    new = tmp_path / "expenses_2026-12-02.db"
    other = tmp_path / "trips_2026-12-09.db"
    for f in (old, new, other):
        f.write_text("x")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    os.utime(other, (9000, 9000))   # trips backups must not count
    assert value(reg, "expenseai_newest_backup_file_timestamp") == 2000


def test_last_backup_is_zero_without_any_backup(m, reg):
    assert value(reg, "expenseai_newest_backup_file_timestamp") == 0


# --- wiring: the real code paths feed the module-level metrics ---

def _count(name, labels=None):
    return metrics.REGISTRY.get_sample_value(name, labels or {}) or 0


def test_inserting_an_expense_counts_its_source():
    before = _count("expenseai_expenses_added_total", {"source": "manual"})
    db.insert_expense(1.0, "Other", "metrics test", date="2026-01-01", source="manual")
    assert _count("expenseai_expenses_added_total", {"source": "manual"}) == before + 1


def test_offline_save_counts_offline_provider():
    before = _count("expenseai_chat_replies_total", {"provider": "offline"})
    with patch("expense_tracker_agent.fallback.backup_llm.extract_expense_with_reason",
               return_value=(None, "not configured")), \
         patch("expense_tracker_agent.fallback.expense_exists", return_value=False):
        fallback.save_offline("3,50 Metrics Test Bakery")
    assert _count("expenseai_chat_replies_total", {"provider": "offline"}) == before + 1


def test_caddy_blocks_metrics_before_the_proxy():
    from pathlib import Path
    text = Path(__file__).resolve().parent.parent.joinpath("Caddyfile").read_text()
    assert "path /metrics" in text and "respond @metrics 404" in text
    assert text.index("respond @metrics 404") < text.index("reverse_proxy")


def test_real_app_serves_metrics_without_login_but_not_through_the_proxy(real_app):
    c = real_app.server.test_client()
    assert c.get("/metrics").status_code == 200
    assert c.get("/metrics", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 404


def test_duplicate_in_chat_tool_counts():
    from expense_tracker_agent import tools
    before = _count("expenseai_duplicate_blocked_total")
    tools.add_expense(2.5, "metrics dup", "Groceries", "Dupmetrics Shop", "2026-01-02")
    tools.add_expense(2.5, "metrics dup", "Groceries", "Dupmetrics Shop", "2026-01-02")
    assert _count("expenseai_duplicate_blocked_total") == before + 1


def test_shortcut_counts_gemini_reply_and_times_the_request():
    from expense_tracker_agent import shortcut
    before = _count("expenseai_chat_replies_total", {"provider": "gemini"})
    timed_before = _count("expenseai_request_seconds_count", {"route": "api_expense"})
    server = Flask(__name__)
    shortcut.init_shortcut_api(server, {"API_TOKEN": "t" * 48})
    with patch("expense_tracker_agent.shortcut.agent_bridge.chat_once", return_value="ok"):
        server.test_client().post("/api/expense", json={"text": "1 nothing"},
                                  headers={"Authorization": "Bearer " + "t" * 48})
    assert _count("expenseai_chat_replies_total", {"provider": "gemini"}) == before + 1
    assert _count("expenseai_request_seconds_count", {"route": "api_expense"}) == timed_before + 1


def test_backup_ai_save_counts_groq_provider():
    from expense_tracker_agent.offline_rules import parse_expense_text
    parsed = parse_expense_text("4,20 Groqmetrics Cafe", selected_date="2026-01-03")
    before = _count("expenseai_chat_replies_total", {"provider": "groq"})
    with patch("expense_tracker_agent.fallback.backup_llm.extract_expense_with_reason",
               return_value=(parsed, None)), \
         patch("expense_tracker_agent.fallback.expense_exists", return_value=False):
        fallback.save_offline("4,20 Groqmetrics Cafe", "2026-01-03")
    assert _count("expenseai_chat_replies_total", {"provider": "groq"}) == before + 1


# --- review fixes ---

def test_metrics_response_has_one_prometheus_content_type(m):
    response = client(m).get("/metrics")
    from prometheus_client import CONTENT_TYPE_LATEST
    assert response.headers.getlist("Content-Type") == [CONTENT_TYPE_LATEST]


def test_recurring_and_reviewed_sources_have_their_own_label(m, reg):
    m.expense_added("recurring")
    m.expense_added("chat_reviewed")
    assert value(reg, "expenseai_expenses_added_total", {"source": "recurring"}) == 1
    assert value(reg, "expenseai_expenses_added_total", {"source": "chat_reviewed"}) == 1
    assert value(reg, "expenseai_expenses_added_total", {"source": "other"}) == 0


def test_recurring_occurrence_is_counted_once_and_a_repeat_is_not():
    before = _count("expenseai_expenses_added_total", {"source": "recurring"})
    rid = 987654
    assert db.insert_recurring_occurrence(rid, 9.0, "Other", "metrics rec", None, "2026-01-05")
    assert not db.insert_recurring_occurrence(rid, 9.0, "Other", "metrics rec", None, "2026-01-05")
    assert _count("expenseai_expenses_added_total", {"source": "recurring"}) == before + 1


def test_shortcut_counts_gemini_when_it_saved_a_row_and_then_failed():
    from expense_tracker_agent import shortcut, tools
    before = _count("expenseai_chat_replies_total", {"provider": "gemini"})

    def saves_then_fails(message):
        tools.add_expense(3.3, "gem", "Groceries", "Gemfail Shop", "2026-01-06")
        raise RuntimeError("timeout")

    with patch("expense_tracker_agent.shortcut.agent_bridge.chat_once", side_effect=saves_then_fails):
        result = shortcut.add_from_text("3,30 Gemfail Shop")
    assert result["status"] == "added"
    assert _count("expenseai_chat_replies_total", {"provider": "gemini"}) == before + 1


def test_shortcut_rows_are_counted_as_apple_pay_not_ai_chat():
    from expense_tracker_agent import shortcut, tools
    apple = _count("expenseai_expenses_added_total", {"source": "apple_pay"})
    chat = _count("expenseai_expenses_added_total", {"source": "ai_chat"})

    def saves(message):
        tools.add_expense(4.4, "x", "Groceries", "Applecount Shop", "2026-01-07")
        return "ok"

    with patch("expense_tracker_agent.shortcut.agent_bridge.chat_once", side_effect=saves):
        result = shortcut.add_from_text("4,40 Applecount Shop")
    assert result["status"] == "added"
    assert _count("expenseai_expenses_added_total", {"source": "apple_pay"}) == apple + 1
    assert _count("expenseai_expenses_added_total", {"source": "ai_chat"}) == chat


def test_a_normal_chat_row_after_a_shortcut_request_is_still_ai_chat():
    from expense_tracker_agent import shortcut, tools
    with patch("expense_tracker_agent.shortcut.agent_bridge.chat_once", return_value="nothing saved"):
        shortcut.add_from_text("no amount here")
    chat = _count("expenseai_expenses_added_total", {"source": "ai_chat"})
    tools.add_expense(5.5, "y", "Groceries", "Chatcount Shop", "2026-01-08")
    assert _count("expenseai_expenses_added_total", {"source": "ai_chat"}) == chat + 1


def test_the_apple_pay_label_is_switched_off_again_when_the_agent_raises():
    from expense_tracker_agent import shortcut, tools
    with patch("expense_tracker_agent.shortcut.agent_bridge.chat_once", side_effect=KeyError("boom")):
        shortcut.add_from_text("6,60 Raise Shop")
    chat = _count("expenseai_expenses_added_total", {"source": "ai_chat"})
    tools.add_expense(6.6, "z", "Groceries", "Raisecount Shop", "2026-01-09")
    assert _count("expenseai_expenses_added_total", {"source": "ai_chat"}) == chat + 1


def test_manual_rows_during_the_label_switch_stay_manual(m, reg):
    with m.count_ai_chat_as("apple_pay"):
        m.expense_added("manual")
        m.expense_added("ai_chat")
    assert value(reg, "expenseai_expenses_added_total", {"source": "manual"}) == 1
    assert value(reg, "expenseai_expenses_added_total", {"source": "apple_pay"}) == 1
    assert value(reg, "expenseai_expenses_added_total", {"source": "ai_chat"}) == 0


# --- optional METRICS_TOKEN ---

TOKEN = "m" * 40


def token_client(m, env):
    server = Flask(__name__)
    metrics.init_metrics(server, m, env)
    return server.test_client()


def test_without_a_token_the_local_scraper_needs_none(m):
    assert token_client(m, {}).get("/metrics").status_code == 200


def test_with_a_token_the_scraper_must_send_it(m):
    c = token_client(m, {"METRICS_TOKEN": TOKEN})
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers={"Authorization": "Bearer wrong" + "x" * 30}).status_code == 401
    assert c.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_token_does_not_open_the_proxy_block(m):
    c = token_client(m, {"METRICS_TOKEN": TOKEN})
    response = c.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}",
                                          "X-Forwarded-For": "203.0.113.9"})
    assert response.status_code == 404


def test_a_short_token_is_refused_at_start(m):
    with pytest.raises(metrics.MetricsConfigError):
        token_client(m, {"METRICS_TOKEN": "short"})


# --- counters start at 0, so the first real event is counted by increase() ---

def test_every_label_combination_exists_at_zero_from_the_start(m, reg):
    for provider in metrics.PROVIDERS:
        assert value(reg, "expenseai_chat_replies_total", {"provider": provider}) == 0
    for source in metrics.SOURCES + ("other",):
        assert value(reg, "expenseai_expenses_added_total", {"source": source}) == 0
    for route in metrics.ROUTES:
        assert value(reg, "expenseai_request_seconds_count", {"route": route}) == 0
    for status in metrics.SHORTCUT_STATUSES:
        assert value(reg, "expenseai_shortcut_requests_total", {"status": status}) == 0
    assert value(reg, "expenseai_duplicate_blocked_total") == 0


def test_the_first_event_goes_from_zero_to_one(m, reg):
    assert value(reg, "expenseai_chat_replies_total", {"provider": "gemini"}) == 0
    m.chat_reply("gemini")
    assert value(reg, "expenseai_chat_replies_total", {"provider": "gemini"}) == 1


def test_series_count_matches_the_label_lists_so_a_new_label_shows_up_here(m, reg):
    from expense_tracker_agent import trip_db
    trip_db.init_trip_db()                                       # the trip gauge needs the table
    buckets = len(metrics.Histogram.DEFAULT_BUCKETS)             # already includes the +Inf bucket
    per_counter = 2                                              # the value and its _created time
    expected = (len(metrics.PROVIDERS) * per_counter
                + (len(metrics.SOURCES) + 1) * per_counter
                + len(metrics.SHORTCUT_STATUSES) * per_counter
                + per_counter                                    # duplicates
                + len(metrics.ROUTES) * (buckets + 3)            # buckets, count, sum, _created
                + 1                                              # newest backup file time
                + 1                                              # last successful backup time
                + len(metrics.SOURCES) + 1                       # saved rows per source (and 'other')
                + 1)                                             # saved trip rows
    assert sum(len(f.samples) for f in reg.collect()) == expected


def test_a_failing_counter_never_changes_the_shortcut_response():
    c = shortcut_client()
    with patch("expense_tracker_agent.shortcut.add_from_text",
               return_value={"status": "something-new", "message": "saved"}):
        response = post(c)
    assert response.status_code == 200
    assert response.get_json()["message"] == "saved"
    with patch.object(metrics.METRICS._shortcut, "labels", side_effect=RuntimeError("boom")):
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "added", "message": "saved"}):
            assert post(c).status_code == 200


# --- Shortcut requests by outcome ---

def test_shortcut_request_counter_by_status(m, reg):
    m.shortcut_request("added")
    m.shortcut_request("unauthorized")
    assert value(reg, "expenseai_shortcut_requests_total", {"status": "added"}) == 1
    assert value(reg, "expenseai_shortcut_requests_total", {"status": "unauthorized"}) == 1


def test_unknown_shortcut_status_is_counted_as_error_and_never_raises(m, reg):
    before = value(reg, "expenseai_shortcut_requests_total", {"status": "error"})
    m.shortcut_request("whatever the client sent")
    assert value(reg, "expenseai_shortcut_requests_total", {"status": "error"}) == before + 1
    assert b"whatever the client sent" not in generate_latest(reg)


SHORT_TOKEN = "t" * 48


def shortcut_client():
    from expense_tracker_agent import shortcut
    server = Flask(__name__)
    shortcut.init_shortcut_api(server, {"API_TOKEN": SHORT_TOKEN})
    return server.test_client()


def shortcut_count(status):
    return _count("expenseai_shortcut_requests_total", {"status": status})


def post(c, token=SHORT_TOKEN, json=None):
    return c.post("/api/expense", json=json if json is not None else {"text": "1 x"},
                  headers={"Authorization": f"Bearer {token}"})


def test_shortcut_counts_a_rejected_token_and_a_bad_request():
    c = shortcut_client()
    unauthorized, bad = shortcut_count("unauthorized"), shortcut_count("bad_request")
    assert post(c, token="x" * 48).status_code == 401
    assert post(c, json={"nope": 1}).status_code == 400
    assert shortcut_count("unauthorized") == unauthorized + 1
    assert shortcut_count("bad_request") == bad + 1


def test_shortcut_counts_added_duplicate_and_error_results():
    c = shortcut_client()
    before = {s: shortcut_count(s) for s in ("added", "duplicate", "error")}
    for status in ("added", "duplicate", "error"):
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": status, "message": "m"}):
            post(c)
    for status in ("added", "duplicate", "error"):
        assert shortcut_count(status) == before[status] + 1


def test_shortcut_counts_a_locked_address():
    c = shortcut_client()
    locked = shortcut_count("locked")
    for _ in range(5):
        post(c, token="y" * 48)
    assert post(c, token=SHORT_TOKEN).status_code == 429
    assert shortcut_count("locked") == locked + 1


def test_shortcut_counts_an_invalid_date_and_an_empty_text_as_bad_requests():
    c = shortcut_client()
    before = shortcut_count("bad_request")
    assert post(c, json={"text": "1 x", "date": "not-a-date"}).status_code == 400
    assert post(c, json={"text": "   "}).status_code == 400
    assert shortcut_count("bad_request") == before + 2


# --- saved rows per source, read from the database at scrape time ---

def _rows(registry, source):
    return registry.get_sample_value("expenseai_expense_rows", {"source": source})


def test_db_counts_every_saved_row_by_source_including_deleted_ones():
    before = db.expense_rows_by_source()
    first = db.insert_expense(1.0, "Other", "rows test a", date="2026-02-01", source="csv_import")
    db.insert_expense(2.0, "Other", "rows test b", date="2026-02-01", source="csv_import")
    db.delete_expense(first)
    after = db.expense_rows_by_source()
    assert after.get("csv_import", 0) == before.get("csv_import", 0) + 2     # a deleted row was still added


def test_rows_gauge_has_every_known_source_even_when_empty(m, reg):
    families = {f.name: f for f in reg.collect()}
    assert "expenseai_expense_rows" in families
    seen = {s.labels["source"] for s in families["expenseai_expense_rows"].samples}
    assert seen == set(metrics.SOURCES) | {"other"}


def test_rows_gauge_matches_the_database(m, reg):
    before = _rows(reg, "receipt_scan")
    db.insert_expense(3.0, "Other", "rows gauge", date="2026-02-02", source="receipt_scan")
    assert _rows(reg, "receipt_scan") == before + 1


def test_rows_with_an_unknown_source_are_counted_as_other(m, reg):
    before = _rows(reg, "other")
    db.insert_expense(4.0, "Other", "rows unknown", date="2026-02-03", source="something_new")
    assert _rows(reg, "other") == before + 1


def test_rows_gauge_is_not_changed_by_a_restart(tmp_path):
    db.insert_expense(5.0, "Other", "rows restart", date="2026-02-04", source="manual")
    first = metrics.Metrics(CollectorRegistry(), backup_dir=tmp_path)
    second = metrics.Metrics(CollectorRegistry(), backup_dir=tmp_path)    # a fresh process
    assert _rows(first.registry, "manual") == _rows(second.registry, "manual") > 0


def test_a_database_error_leaves_the_rows_gauge_out_and_the_scrape_working(m, reg):
    with patch("expense_tracker_agent.db.expense_rows_by_source", side_effect=RuntimeError("locked")):
        families = {f.name for f in reg.collect()}
    assert "expenseai_expense_rows" not in families
    assert "expenseai_newest_backup_file_timestamp" in families


def test_metrics_endpoint_serves_the_rows_gauge(m):
    body = client(m).get("/metrics").data
    assert b'expenseai_expense_rows{source="apple_pay"}' in body


# --- saved trip expenses: one total from trips.db, no trip names ---

def _trip_rows(registry):
    return registry.get_sample_value("expenseai_trip_expense_rows")


def test_trip_rows_gauge_counts_every_trip_expense_including_deleted_ones(m, reg):
    from expense_tracker_agent import trip_db
    trip_db.init_trip_db()
    before = _trip_rows(reg)
    trip = trip_db.create_trip("Metrics trip")
    first = trip_db.insert_trip_expense(trip, 2.0, "Cafe", "Food & Dining", None, "2026-02-05")
    trip_db.insert_trip_expense(trip, 3.0, "Bus", "Transport", None, "2026-02-05")
    trip_db.delete_trip_expense(first)
    trip_db.delete_trip(trip)
    assert _trip_rows(reg) == before + 2


def test_trip_rows_gauge_has_no_trip_names(m, reg):
    families = {f.name: f for f in reg.collect()}
    assert all(not s.labels for s in families["expenseai_trip_expense_rows"].samples)


def test_a_trips_database_error_leaves_the_trip_gauge_out_and_the_scrape_working(m, reg):
    with patch("expense_tracker_agent.trip_db.count_all_trip_expense_rows", side_effect=RuntimeError("locked")):
        families = {f.name for f in reg.collect()}
    assert "expenseai_trip_expense_rows" not in families
    assert "expenseai_expense_rows" in families


def test_metrics_endpoint_serves_the_trip_gauge(m):
    assert b"expenseai_trip_expense_rows " in client(m).get("/metrics").data


# --- time of the last fully successful nightly backup (written by scripts/backup_db.py) ---

def _success(registry):
    return registry.get_sample_value("expenseai_last_backup_success_timestamp")


def test_last_backup_success_is_zero_without_a_marker(m, reg):
    assert _success(reg) == 0


def test_last_backup_success_reads_the_marker_the_script_writes(m, reg, tmp_path):
    from expense_tracker_agent.paths import BACKUP_SUCCESS_MARKER
    (tmp_path / BACKUP_SUCCESS_MARKER).write_text("1765000000.5")
    assert _success(reg) == 1765000000.5


def test_a_backup_file_alone_is_not_a_success(m, reg, tmp_path):
    (tmp_path / "expenses_2026-12-14.db").write_text("x")      # e.g. a deploy's safety copy
    assert _success(reg) == 0
    assert value(reg, "expenseai_newest_backup_file_timestamp") > 0


def test_a_broken_marker_counts_as_no_success_and_the_scrape_works(m, reg, tmp_path):
    from expense_tracker_agent.paths import BACKUP_SUCCESS_MARKER
    (tmp_path / BACKUP_SUCCESS_MARKER).write_text("not a number")
    assert _success(reg) == 0
    assert value(reg, "expenseai_newest_backup_file_timestamp") is not None


def test_metrics_endpoint_serves_the_backup_success_time(m):
    assert b"expenseai_last_backup_success_timestamp " in client(m).get("/metrics").data
