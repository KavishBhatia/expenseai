# pages/add_expense.py
import re
from datetime import date as _date

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, clientside_callback, dcc, html

from expense_tracker_agent import agent_bridge, fallback, item_question
from expense_tracker_agent.db import fetch_expenses
from expense_tracker_agent.metrics import METRICS

dash.register_page(__name__, path="/add", name="Add Expense")


def _bubble(text: str, is_user: bool):
    return html.Div(text, style={
        "background": "#0d9488" if is_user else "#e9ecef",
        "color": "white" if is_user else "#333",
        "padding": "8px 12px",
        "borderRadius": "12px",
        "marginBottom": "8px",
        "maxWidth": "85%",
        "marginLeft": "auto" if is_user else "0",
        "fontSize": "14px",
        "whiteSpace": "pre-wrap",
    })


_TYPING_INDICATOR = html.Div(
    [html.Span(className="typing-dot"),
     html.Span(className="typing-dot"),
     html.Span(className="typing-dot")],
    className="typing-indicator",
)


# Runs in the browser after the chat changes: show the newest message at the bottom of the box.
SCROLL_JS = """
function(children) {
    var box = document.getElementById('chat-history');
    if (!box) { return window.dash_clientside.no_update; }
    if (!box.dataset.watching) {
        // remember whether the user scrolled up to read, so a refresh does not pull them down
        box.dataset.watching = '1';
        box.dataset.atBottom = '1';
        box.addEventListener('scroll', function () {
            var near = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
            box.dataset.atBottom = near ? '1' : '0';
        });
    }
    // a message you just sent (typing indicator shown) always scrolls down
    var justSent = box.querySelector('.typing-indicator') !== null;
    if (box.dataset.atBottom === '1' || justSent) {
        setTimeout(function () { box.scrollTop = box.scrollHeight; }, 50);
    }
    return window.dash_clientside.no_update;
}
"""

clientside_callback(
    SCROLL_JS,
    Output("chat-scroll-sink", "data"),
    Input("chat-history", "children"),
)


def _fmt_date(iso):
    try:
        y, m, d = iso.split("-")
        return f"{d}/{m}/{y}"
    except Exception:
        return iso


def _recent_list():
    """The eight newest expenses, shown next to the chat (also when the page opens)."""
    recent = fetch_expenses()[-8:][::-1]
    items = [
        dbc.ListGroupItem([
            html.Span(r["description"], className="fw-semibold"),
            html.Span(f" — €{r['amount']:.2f}", className="text-muted"),
            html.Br(),
            html.Small(f"{_fmt_date(r['date'])} · {r['category']}", className="text-muted"),
        ])
        for r in recent
    ]
    return dbc.ListGroup(items) if items else html.P("No expenses yet.", className="text-muted")


def layout():
    return dbc.Row([
        # Left: chat panel
        dbc.Col([
            html.H5("Chat with your expense agent", className="mb-3"),
            html.Div(id="chat-history", className="chat-history"),
            dbc.Row([
                dbc.Col([
                    html.Label("Message", className="small text-muted mb-1"),
                    dbc.InputGroup([
                        dbc.Input(
                            id="chat-input",
                            placeholder='e.g. "€10 at Edeka" or "€3 beer, part of Edeka shop"',
                            type="text",
                            debounce=False,
                        ),
                        dbc.Button("Send", id="chat-send", color="primary", n_clicks=0),
                    ]),
                ], md=8, className="order-md-2 mb-2 mb-md-0"),
                dbc.Col([
                    html.Label("Date", className="small text-muted mb-1"),
                    dcc.DatePickerSingle(
                        id="expense-date-picker",
                        date=_date.today().isoformat(),
                        display_format="DD MMM YYYY",
                        placeholder="Today",
                        clearable=True,
                        style={"width": "100%"},
                    ),
                ], md=4, className="order-md-1"),
            ]),
            dcc.Store(id="chat-scroll-sink"),
            dcc.Store(id="chat-messages", data=[]),
            dcc.Store(id="pending-chat-store", data={"status": "idle"}),
        ], md=7),

        # Right: recent expenses
        dbc.Col([
            html.H5("Recent expenses", className="mb-3"),
            html.Div(_recent_list(), id="recent-expenses-list"),
        ], md=5, className="mt-4 mt-md-0"),
    ])


@callback(
    Output("chat-history", "children"),
    Output("chat-input", "value"),
    Output("chat-messages", "data"),
    Output("pending-chat-store", "data"),
    Output("chat-send", "disabled"),
    Output("chat-input", "disabled"),
    Input("chat-send", "n_clicks"),
    Input("chat-input", "n_submit"),
    State("chat-input", "value"),
    State("chat-messages", "data"),
    State("expense-date-picker", "date"),
    prevent_initial_call=True,
)
def handle_chat_immediate(n_clicks, n_submit, user_input, messages, selected_date):
    """Step 1: show user message + typing indicator instantly, clear input, lock UI."""
    if not user_input or not user_input.strip():
        return (
            dash.no_update,
            dash.no_update,
            dash.no_update,
            dash.no_update,
            dash.no_update,
            dash.no_update,
        )

    display_text = user_input.strip() + (f"  [{selected_date[:10]}]" if selected_date else "")
    agent_text = user_input.strip()
    if selected_date:
        agent_text = f"On {selected_date[:10]}: {agent_text}"

    updated_messages = (messages or []) + [{"role": "user", "text": display_text}]
    bubbles = [_bubble(m["text"], m["role"] == "user") for m in updated_messages]
    bubbles.append(_TYPING_INDICATOR)

    return (
        bubbles,
        "",   # clear input
        updated_messages,
        {"agent_text": agent_text, "display_text": display_text, "selected_date": selected_date},
        True,  # disable send button
        True,  # disable input
    )


@callback(
    Output("chat-history", "children", allow_duplicate=True),
    Output("chat-messages", "data", allow_duplicate=True),
    Output("recent-expenses-list", "children"),
    Output("pending-chat-store", "data", allow_duplicate=True),
    Output("chat-send", "disabled", allow_duplicate=True),
    Output("chat-input", "disabled", allow_duplicate=True),
    Input("pending-chat-store", "data"),
    State("chat-messages", "data"),
    prevent_initial_call=True,
)
def handle_chat_response(pending, messages):
    """Step 2: call the agent, replace typing indicator with response, unlock UI."""
    if not isinstance(pending, dict) or pending.get("status") == "idle" or "agent_text" not in pending:
        return dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update

    agent_text = pending["agent_text"]
    selected_date = pending.get("selected_date")

    # A store that sells many things and no item ("4.5 at Edeka"): ask here, in code, instead of
    # hoping the model asks. The answer comes back as the next message and is joined to this one.
    action, agent_text = item_question.decide(agent_text)
    if action == item_question.ASK:
        updated_messages = (messages or []) + [{"role": "agent", "text": agent_text}]
        bubbles = [_bubble(m["text"], m["role"] == "user") for m in updated_messages]
        return bubbles, updated_messages, dash.no_update, {"status": "idle"}, False, False

    with agent_bridge.exclusive():  # no Shortcut call may save a row between the snapshot and the check
        id_before = max((r["id"] for r in fetch_expenses()), default=0)
        try:
            with METRICS.timed("chat"):
                response = agent_bridge.chat(agent_text)
            METRICS.chat_reply("gemini")
        except agent_bridge.AgentStillRunning:
            # The agent may still save this expense: a fallback save now could duplicate it.
            response = ("⏳ The AI is still working on a request. Check Recent expenses before "
                        "adding it again.")
        except Exception:
            # Only rows the agent saved (source ai_chat) since the snapshot are this chat's.
            saved_by_agent = [r for r in fetch_expenses()
                              if r["id"] > id_before and r["source"] == "ai_chat"]
            if saved_by_agent:
                METRICS.chat_reply("gemini")
                last = max(saved_by_agent, key=lambda r: r["id"])
                response = (
                    f"⚠️ AI hit an error but your expense was saved: "
                    f"{last['description']} €{last['amount']:.2f} [{last['category']}]"
                )
            else:
                fallback_text = re.sub(r"^On \d{4}-\d{2}-\d{2}: ", "", agent_text)
                response, _saved = fallback.save_offline(fallback_text, selected_date)

    updated_messages = (messages or []) + [{"role": "agent", "text": response}]

    bubbles = [_bubble(m["text"], m["role"] == "user") for m in updated_messages]

    recent_list = _recent_list()

    return bubbles, updated_messages, recent_list, {"status": "idle"}, False, False
