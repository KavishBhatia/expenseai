"""Apple Pay Shortcut endpoint: POST /api/expense with a Bearer token, same pipeline as the chat."""
from unittest.mock import patch

import pytest
from flask import Flask
from werkzeug.security import generate_password_hash

from expense_tracker_agent import db, shortcut, tools
from expense_tracker_agent.auth import init_auth

TOKEN = "t" * 48
PASSWORD = "correct horse battery staple"
AUTH_ENV = {"APP_USERNAME": "kavish", "APP_PASSWORD_HASH": generate_password_hash(PASSWORD),
            "SECRET_KEY": "s" * 40}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clean_db():
    with db._conn() as conn:
        conn.execute("DELETE FROM expenses")
    yield


def rows():
    return db.fetch_expenses()


def gemini_adds(amount=4.8, description="Milk", category="Groceries", merchant="Edeka", date=None):
    """A stand-in for the Gemini agent: it calls the real add_expense tool, like the agent does."""
    def fake(message):
        reply = tools.add_expense(amount, description, category, merchant, date)
        return reply
    return fake


def make_app(env=None, with_login=False, clock=None):
    app = Flask(__name__)

    @app.get("/history")
    def history():
        return "history"

    if with_login:
        init_auth(app, AUTH_ENV)
    shortcut.init_shortcut_api(app, {"API_TOKEN": TOKEN} if env is None else env, clock or Clock())
    return app


def post(client, body=None, token=TOKEN, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return client.post("/api/expense", json=body if body is not None else {"text": "4.80 Edeka milk"},
                       headers=headers, **kw)


# --------------------------------------------------------------------------- token
class TestToken:
    def test_missing_token_is_401_without_details(self):
        client = make_app().test_client()
        resp = post(client, token=None)
        assert resp.status_code == 401
        assert resp.get_json() == {"status": "error", "message": "unauthorized"}

    def test_wrong_token_is_401(self):
        resp = post(make_app().test_client(), token="x" * 48)
        assert resp.status_code == 401
        assert resp.get_json()["message"] == "unauthorized"

    def test_token_with_wrong_scheme_is_401(self):
        client = make_app().test_client()
        resp = client.post("/api/expense", json={"text": "4 beer"}, headers={"Authorization": f"Basic {TOKEN}"})
        assert resp.status_code == 401

    def test_login_session_does_not_replace_the_token(self):
        app = make_app(with_login=True)
        client = app.test_client()
        client.post("/login", data={"username": "kavish", "password": PASSWORD})
        assert client.get("/history").status_code == 200  # logged in
        resp = post(client, token=None)
        assert resp.status_code == 401
        assert rows() == []

    def test_token_does_not_open_other_pages(self):
        app = make_app(with_login=True)
        resp = app.test_client().get("/history", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 302 and "/login" in resp.headers["Location"]

    def test_valid_token_passes_the_login_guard(self):
        app = make_app(with_login=True)
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "added", "message": "ok"}):
            resp = post(app.test_client())
        assert resp.status_code == 200

    def test_endpoint_is_off_without_a_token_setting(self):
        app = make_app(env={})
        resp = post(app.test_client())
        assert resp.status_code == 404

    def test_short_token_setting_is_refused(self):
        with pytest.raises(shortcut.ShortcutConfigError):
            make_app(env={"API_TOKEN": "short"})

    def test_five_wrong_tokens_lock_the_address_even_for_the_right_token(self):
        clock = Clock()
        client = make_app(clock=clock).test_client()
        for _ in range(5):
            assert post(client, token="x" * 48).status_code == 401
        assert post(client).status_code == 429
        assert rows() == []
        clock.now += 15 * 60 + 1
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "added", "message": "ok"}):
            assert post(client).status_code == 200

    def test_get_is_not_allowed(self):
        client = make_app().test_client()
        assert client.get("/api/expense", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 405


# --------------------------------------------------------------------------- input
class TestInput:
    @pytest.mark.parametrize("body", [
        {}, {"text": ""}, {"text": "   "}, {"text": 5}, {"text": "x" * 501},
        {"text": "4 beer", "date": "not-a-date"}, {"text": "4 beer", "date": 20261201},
        [], "just text",
    ])
    def test_bad_input_is_400_and_never_calls_the_pipeline(self, body):
        client = make_app().test_client()
        with patch("expense_tracker_agent.shortcut.add_from_text") as pipeline:
            resp = post(client, body=body)
        assert resp.status_code == 400
        assert resp.get_json()["status"] == "error"
        pipeline.assert_not_called()

    def test_non_json_body_is_400(self):
        client = make_app().test_client()
        resp = client.post("/api/expense", data="4 beer", headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 400

    def test_text_and_date_reach_the_pipeline_trimmed(self):
        client = make_app().test_client()
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "added", "message": "ok"}) as pipeline:
            resp = post(client, body={"text": "  4.80 Edeka  ", "date": "2026-12-01"})
        assert resp.status_code == 200
        pipeline.assert_called_once_with("4.80 Edeka", "2026-12-01")

    def test_duplicate_is_200_and_error_result_is_422(self):
        client = make_app().test_client()
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "duplicate", "message": "dup"}):
            assert post(client).status_code == 200
        with patch("expense_tracker_agent.shortcut.add_from_text",
                   return_value={"status": "error", "message": "no"}):
            assert post(client).status_code == 422


# --------------------------------------------------------------------------- pipeline
class TestAddFromText:
    def test_gemini_row_is_saved_with_the_apple_pay_source(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=gemini_adds()):
            result = shortcut.add_from_text("4.80 Edeka milk")
        assert result["status"] == "added"
        assert "4.80" in result["message"] and "Edeka" in result["message"]
        [row] = rows()
        assert row["source"] == "apple_pay"
        assert row["amount"] == 4.8

    def test_only_rows_added_by_this_call_are_relabelled(self):
        old = db.insert_expense(9.0, "Groceries", "old", "Rewe", "2026-01-01", source="ai_chat")
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=gemini_adds()):
            shortcut.add_from_text("4.80 Edeka milk")
        by_id = {r["id"]: r for r in rows()}
        assert by_id[old]["source"] == "ai_chat"

    def test_gemini_duplicate_is_reported_and_nothing_is_added(self):
        db.insert_expense(4.8, "Groceries", "Milk", "Edeka", "2026-12-01")
        with patch("expense_tracker_agent.agent_bridge.chat_once",
                   side_effect=gemini_adds(date="2026-12-01")):
            result = shortcut.add_from_text("4.80 Edeka milk", "2026-12-01")
        assert result["status"] == "duplicate"
        assert len(rows()) == 1

    def test_gemini_answer_without_a_saved_row_is_an_error(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", return_value="Which store was it?"):
            result = shortcut.add_from_text("something")
        assert result["status"] == "error"
        assert rows() == []

    def test_date_is_given_to_gemini_the_same_way_the_chat_does(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", return_value="?") as chat_once:
            shortcut.add_from_text("4.80 Edeka milk", "2026-12-01")
        assert chat_once.call_args[0][0] == "On 2026-12-01: 4.80 Edeka milk"

    def test_without_a_date_the_text_goes_as_it_is(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", return_value="?") as chat_once:
            shortcut.add_from_text("4.80 Edeka milk")
        assert chat_once.call_args[0][0] == "4.80 Edeka milk"

    def test_gemini_down_falls_back_and_flags_the_row_for_recheck(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=RuntimeError("503")):
            result = shortcut.add_from_text("4.80 Edeka milk", "2026-12-01")
        assert result["status"] == "added"
        [row] = rows()
        assert row["source"] in db.OFFLINE_SOURCES
        assert row["date"] == "2026-12-01"

    def test_gemini_down_duplicate_is_reported(self):
        db.insert_expense(4.8, "Groceries", "Milk", "Edeka", "2026-12-01")
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=RuntimeError("503")):
            result = shortcut.add_from_text("4.80 Edeka milk", "2026-12-01")
        assert result["status"] == "duplicate"
        assert len(rows()) == 1

    def test_gemini_down_and_unreadable_text_is_an_error(self):
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=RuntimeError("503")):
            result = shortcut.add_from_text("hello there", None)
        assert result["status"] == "error"
        assert rows() == []

    def test_gemini_error_after_the_row_was_saved_still_counts_as_added(self):
        def saves_then_fails(message):
            tools.add_expense(4.8, "Milk", "Groceries", "Edeka", None)
            raise RuntimeError("stream broke")
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=saves_then_fails):
            result = shortcut.add_from_text("4.80 Edeka milk")
        assert result["status"] == "added"
        assert len(rows()) == 1
        assert rows()[0]["source"] == "apple_pay"


class TestWiring:
    def test_real_app_has_the_endpoint_closed_to_unauthenticated_callers(self, real_app):
        client = real_app.server.test_client()
        resp = client.post("/api/expense", json={"text": "4 beer"})
        assert resp.status_code in (401, 404)  # 404 when no API_TOKEN is configured
        assert any(r.rule == "/api/expense" for r in real_app.server.url_map.iter_rules())


# ------------------------------------------------------- review fixes (Copilot, PR 57)
import threading  # noqa: E402


def _lock_is_held_by_someone_else():
    from expense_tracker_agent import agent_bridge
    result = []

    def probe():
        got = agent_bridge._lock.acquire(blocking=False)
        if got:
            agent_bridge._lock.release()
        result.append(not got)

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return result[0]


class TestRecurringHookSkipsTheTokenPath:
    def test_invalid_token_request_does_no_recurring_data_work(self, real_app):
        with patch("app.recurring.ensure_generated_today") as catch_up:
            real_app.server.test_client().post("/api/expense", json={"text": "4 beer"})
        catch_up.assert_not_called()


class TestOneRequestOwnsItsRows:
    def test_whole_pipeline_runs_under_the_agent_lock(self):
        seen = []

        def fake(message):
            seen.append(_lock_is_held_by_someone_else())
            return "?"
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=fake):
            shortcut.add_from_text("hello")
        assert seen == [True]

    def test_fallback_also_runs_under_the_lock(self):
        seen = []

        def fake_save(text, date):
            seen.append(_lock_is_held_by_someone_else())
            return "x", False
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=RuntimeError("503")), \
             patch("expense_tracker_agent.fallback.save_offline", side_effect=fake_save):
            shortcut.add_from_text("hello")
        assert seen == [True]

    def test_rows_from_other_sources_in_the_meantime_are_not_claimed(self):
        def fake(message):
            db.insert_expense(7.0, "Groceries", "typed by hand", "Rewe", "2026-12-02", source="manual")
            return tools.add_expense(4.8, "Milk", "Groceries", "Edeka", None)
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=fake):
            result = shortcut.add_from_text("4.80 Edeka milk")
        sources = {r["merchant"]: r["source"] for r in rows()}
        assert sources == {"Rewe": "manual", "Edeka": "apple_pay"}
        assert "Rewe" not in result["message"]

    def test_hand_added_row_alone_is_not_reported_as_added(self):
        def fake(message):
            db.insert_expense(7.0, "Groceries", "typed by hand", "Rewe", "2026-12-02", source="manual")
            return "Which store?"
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=fake):
            result = shortcut.add_from_text("something")
        assert result["status"] == "error"


class TestTimeoutNeverDoublesARow:
    def test_agent_still_running_means_no_fallback_save(self):
        from expense_tracker_agent.agent_bridge import AgentStillRunning
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=AgentStillRunning()), \
             patch("expense_tracker_agent.fallback.save_offline") as offline:
            result = shortcut.add_from_text("4.80 Edeka milk")
        offline.assert_not_called()
        assert result["status"] == "error"
        assert rows() == []


class TestNoAgentTextLeaks:
    def test_agent_reply_without_a_saved_row_is_not_returned(self):
        secret = "Your last expenses: Rewe 20.00, Amazon 99.00"
        with patch("expense_tracker_agent.agent_bridge.chat_once", return_value=secret):
            result = shortcut.add_from_text("list my recent expenses")
        assert result["status"] == "error"
        assert "Rewe" not in result["message"] and "Amazon" not in result["message"]

    def test_duplicate_message_is_ours_not_the_agents(self):
        reply = "⚠️ Possible duplicate: a Edeka expense of €4.80 already exists. Also: Rewe 20.00"
        with patch("expense_tracker_agent.agent_bridge.chat_once", return_value=reply):
            result = shortcut.add_from_text("4.80 Edeka")
        assert result["status"] == "duplicate"
        assert "Rewe" not in result["message"]


class TestActiveTrip:
    """While a trip is active, Apple Pay expenses go to the trip and stay out of expense.db."""

    @pytest.fixture(autouse=True)
    def trips(self):
        from expense_tracker_agent import trip_db
        trip_db.init_trip_db()
        with trip_db._conn() as con:
            con.execute("DELETE FROM trip_expenses")
            con.execute("DELETE FROM trips")
        yield trip_db
        trip_db.set_active_trip(None)

    def test_expense_goes_to_the_active_trip(self, trips):
        trip_id = trips.create_trip("Lisbon")
        trips.set_active_trip(trip_id)
        with patch("expense_tracker_agent.agent_bridge.chat_once", gemini_adds(date="2026-12-01")):
            result = shortcut.add_from_text("4.80 Edeka milk")
        assert result["status"] == "added"
        assert "Lisbon" in result["message"]
        assert rows() == []
        saved = trips.fetch_trip_expenses(trip_id)
        assert [(e["amount"], e["merchant"], e["date"]) for e in saved] == [(4.8, "Edeka", "2026-12-01")]

    def test_without_an_active_trip_nothing_changes(self, trips):
        trips.create_trip("Lisbon")
        with patch("expense_tracker_agent.agent_bridge.chat_once", gemini_adds()):
            result = shortcut.add_from_text("4.80 Edeka milk")
        assert result["status"] == "added" and "trip" not in result["message"].lower()
        assert len(rows()) == 1

    def test_ending_the_trip_sends_expenses_back_to_the_main_list(self, trips):
        trips.set_active_trip(trips.create_trip("Lisbon"))
        trips.set_active_trip(None)
        with patch("expense_tracker_agent.agent_bridge.chat_once", gemini_adds()):
            shortcut.add_from_text("4.80 Edeka milk")
        assert len(rows()) == 1

    def test_a_deleted_active_trip_is_ignored(self, trips):
        trip_id = trips.create_trip("Lisbon")
        trips.set_active_trip(trip_id)
        trips.delete_trip(trip_id)
        assert trips.get_active_trip() is None
        with patch("expense_tracker_agent.agent_bridge.chat_once", gemini_adds()):
            shortcut.add_from_text("4.80 Edeka milk")
        assert len(rows()) == 1

    def test_only_one_trip_is_active(self, trips):
        first, second = trips.create_trip("A"), trips.create_trip("B")
        trips.set_active_trip(first)
        trips.set_active_trip(second)
        assert trips.get_active_trip()["name"] == "B"

    def test_duplicate_in_the_trip_is_not_saved_twice(self, trips):
        trip_id = trips.create_trip("Lisbon")
        trips.set_active_trip(trip_id)
        for _ in range(2):
            with patch("expense_tracker_agent.agent_bridge.chat_once", gemini_adds(date="2026-12-01")):
                result = shortcut.add_from_text("4.80 Edeka milk")
        assert result["status"] == "duplicate"
        assert len(trips.fetch_trip_expenses(trip_id)) == 1
        assert rows() == []

    def test_fallback_path_also_goes_to_the_trip(self, trips):
        trip_id = trips.create_trip("Lisbon")
        trips.set_active_trip(trip_id)
        with patch("expense_tracker_agent.agent_bridge.chat_once", side_effect=RuntimeError("down")):
            result = shortcut.add_from_text("4.80 at Edeka")
        assert result["status"] == "added" and "Lisbon" in result["message"]
        assert rows() == []
        assert len(trips.fetch_trip_expenses(trip_id)) == 1
