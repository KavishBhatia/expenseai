"""The Grafana dashboard file: valid JSON, queries only use metrics the app really exposes, no stack details."""
import json
import re
from pathlib import Path

from expense_tracker_agent import metrics

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "docs" / "grafana" / "expenseai-dashboard.json"
DASHBOARD = json.loads(PATH.read_text())
PANELS = [p for p in DASHBOARD["panels"] if p["type"] != "row"]


def exposed_metric_names():
    names = set()
    for family in metrics.REGISTRY.collect():
        if family.type == "counter":
            names |= {family.name + "_total", family.name + "_created"}
        elif family.type == "histogram":
            names |= {family.name + s for s in ("_bucket", "_count", "_sum", "_created")}
        else:
            names.add(family.name)
    return names


def exprs():
    return [t["expr"] for p in PANELS for t in p["targets"]]


def test_dashboard_has_a_title_and_a_stable_uid_so_reimport_replaces_it():
    assert DASHBOARD["title"] == "ExpenseAI"
    assert DASHBOARD["uid"] == "expenseai-overview"


def test_every_panel_has_a_title_a_unique_id_and_a_query():
    assert len({p["id"] for p in PANELS}) == len(PANELS)
    for p in PANELS:
        assert p["title"].strip()
        assert p["targets"]


def test_every_metric_in_every_query_is_one_the_app_exposes():
    allowed = exposed_metric_names() | {"up"}
    used = {m for e in exprs() for m in re.findall(r"\b(?:expenseai_[a-z_]+|up)\b", e)}
    assert used, "no metrics found in queries"
    assert used <= allowed, sorted(used - allowed)


def test_the_dashboard_covers_what_we_wanted_to_see():
    joined = " ".join(exprs())
    for needle in ("expenseai_chat_replies_total", "expenseai_request_seconds_bucket",
                   "expenseai_expense_rows", "expenseai_duplicate_blocked_total",
                   "expenseai_newest_backup_file_timestamp", 'up{job="expenseai"}'):
        assert needle in joined, needle


def test_datasource_is_a_variable_so_it_imports_into_any_grafana():
    assert any(v["name"] == "datasource" and v["type"] == "datasource" and v["query"] == "prometheus"
               for v in DASHBOARD["templating"]["list"])
    for p in PANELS:
        assert p["datasource"]["uid"] == "${datasource}"
        for t in p["targets"]:
            assert t["datasource"]["uid"] == "${datasource}"


def test_file_has_no_stack_name_user_id_or_token():
    text = PATH.read_text()
    for bad in ("grafana.net", "cosmicdahlia", "3844079", "glc_"):
        assert bad not in text


def test_guide_tells_how_to_import_the_dashboard_file():
    guide = (ROOT / "docs" / "deploy-oracle.md").read_text()
    assert "docs/grafana/expenseai-dashboard.json" in guide


# --- polish: zero instead of "No data", honest tile name ---

def panel_by_title(title):
    return next(p for p in PANELS if p["title"] == title)


def test_count_tiles_show_zero_when_nothing_happened_yet():
    for title in ("Duplicates blocked", "Offline replies"):
        expr = panel_by_title(title)["targets"][0]["expr"]
        assert expr.endswith(" or vector(0)"), title


def test_backup_tile_says_it_measures_the_file_not_a_finished_backup():
    assert panel_by_title("Newest backup file age")


# --- the alert rules file ---

import yaml  # noqa: E402

ALERTS = yaml.safe_load((ROOT / "docs" / "grafana" / "expenseai-alerts.yaml").read_text())
RULES = [r for g in ALERTS["groups"] for r in g["rules"]]


def rule(name):
    return next(r for r in RULES if r["alert"] == name)


def test_scrape_down_alert_fires_after_ten_minutes_for_down_or_missing_data():
    r = rule("ExpenseAIScrapeDown")
    assert r["for"] == "10m"
    assert 'up{job="expenseai"} == 0' in r["expr"]
    assert 'absent(up{job="expenseai"})' in r["expr"]      # Alloy itself down: no series at all
    assert r["annotations"]["summary"].strip()


def test_alert_queries_use_only_metrics_the_app_exposes():
    allowed = exposed_metric_names() | {"up"}
    used = {m for r in RULES for m in re.findall(r"\b(?:expenseai_[a-z_]+|up)\b", r["expr"])}
    assert used and used <= allowed


def test_alerts_file_has_no_stack_name_user_id_or_token():
    text = (ROOT / "docs" / "grafana" / "expenseai-alerts.yaml").read_text()
    for bad in ("grafana.net", "cosmicdahlia", "3844079", "glc_"):
        assert bad not in text


def test_guide_explains_the_alert_import_and_the_email_contact_point():
    guide = (ROOT / "docs" / "deploy-oracle.md").read_text()
    assert "docs/grafana/expenseai-alerts.yaml" in guide
    assert "contact point" in guide.lower()


def test_guide_uses_the_real_menu_name_and_warns_that_imported_rules_can_be_paused():
    guide = (ROOT / "docs" / "deploy-oracle.md").read_text()
    section = guide[guide.index("Alert by email"):]
    assert "More → Import alert rules" in section
    assert "Import to Grafana-managed rules" not in guide
    assert "paused" in section and "Resume" in section and "Normal" in section


def test_alerts_file_header_uses_the_same_menu_name():
    header = (ROOT / "docs" / "grafana" / "expenseai-alerts.yaml").read_text().split("groups:")[0]
    assert "Import alert rules" in header
    assert "Import to Grafana-managed rules" not in header


# --- charts: fixed windows, Apple Pay from the Shortcut request counter ---

def test_apple_pay_tile_counts_saved_apple_pay_rows():
    expr = panel_by_title("Apple Pay adds")["targets"][0]["expr"]
    assert 'expenseai_expense_rows{source="apple_pay"}' in expr
    assert "increase(" not in expr and "$__range" in expr


def test_expenses_added_tile_is_exact_not_extrapolated():
    expr = panel_by_title("Expenses added")["targets"][0]["expr"]
    assert "max_over_time(expenseai_expense_rows[$__range])" in expr
    assert "min_over_time(expenseai_expense_rows[$__range])" in expr
    assert "increase(" not in expr and "rate(" not in expr


def test_a_panel_shows_shortcut_requests_by_outcome_including_failures():
    p = panel_by_title("Apple Pay Shortcut requests by outcome")
    expr = p["targets"][0]["expr"]
    assert "sum by (status)" in expr and "expenseai_shortcut_requests_total" in expr
    assert "status" in p["targets"][0]["legendFormat"]


def test_by_source_chart_is_exact_from_saved_rows():
    p = panel_by_title("Expenses added by source")
    expr = p["targets"][0]["expr"]
    assert expr.count("expenseai_expense_rows") == 2 and "offset $__interval" in expr
    assert "increase(" not in expr and not expr.startswith("round(")
    assert p["interval"] == "5m"
    assert "approximate" not in p["description"].lower()
    assert "saved rows" in p["description"].lower()


def test_request_charts_still_use_fixed_windows_and_say_they_are_approximate():
    for title in ("Requests by route", "Apple Pay Shortcut requests by outcome"):
        p = panel_by_title(title)
        expr = p["targets"][0]["expr"]
        assert "[$__interval]" in expr and "$__rate_interval" not in expr, title
        assert expr.startswith("round("), title
        assert p["interval"] == "5m", title
        assert "approximate" in p["description"].lower(), title


def test_apple_pay_tile_and_outcome_panel_explain_their_limits():
    assert "marked apple_pay" in panel_by_title("Apple Pay adds")["description"].lower()
    outcome = panel_by_title("Apple Pay Shortcut requests by outcome")["description"].lower()
    assert "scanner" in outcome


def test_guide_and_readme_say_expense_totals_come_from_the_database():
    guide = (ROOT / "docs" / "deploy-oracle.md").read_text()
    readme = (ROOT / "README.md").read_text()
    assert "from the database" in guide
    assert "from the database" in readme


def test_trip_tile_counts_saved_trip_rows_exactly():
    expr = panel_by_title("Trip expenses added")["targets"][0]["expr"]
    assert "max_over_time(expenseai_trip_expense_rows[$__range])" in expr
    assert "min_over_time(expenseai_trip_expense_rows[$__range])" in expr
    assert "increase(" not in expr and "rate(" not in expr


def test_by_source_chart_also_shows_trip_expenses_as_their_own_series():
    p = panel_by_title("Expenses added by source")
    trip = [t for t in p["targets"] if "expenseai_trip_expense_rows" in t["expr"]]
    assert len(trip) == 1 and trip[0]["legendFormat"] == "trip"
    assert "offset $__interval" in trip[0]["expr"]


def test_panels_do_not_overlap():
    boxes = [(p["id"], p["gridPos"]) for p in PANELS]
    for i, (a_id, a) in enumerate(boxes):
        for b_id, b in boxes[i + 1:]:
            apart = (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                     or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])
            assert apart, (a_id, b_id)


def test_backup_alert_fires_when_the_last_success_is_older_than_a_night_plus_slack():
    r = rule("ExpenseAIBackupMissing")
    assert "expenseai_last_backup_success_timestamp" in r["expr"]
    assert "time() -" in r["expr"] and "> 93600" in r["expr"]        # 26 hours
    assert r["for"] in ("15m", "30m")
    assert r["labels"]["severity"] == "critical"
    assert "backup_db.py" in r["annotations"]["description"]


def test_backup_alert_does_not_use_the_plain_backup_file_time():
    # A deploy's safety copy and a failed Drive upload both leave a fresh file behind.
    assert "newest_backup_file" not in rule("ExpenseAIBackupMissing")["expr"]
