# pages/trips.py
import json
import threading

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback, dcc, html

from expense_tracker_agent.double_submit import is_recent
from expense_tracker_agent.trip_db import (create_trip, delete_trip, fetch_trip, fetch_trips,
                                           get_active_trip, restore_trip, set_active_trip)

dash.register_page(__name__, path="/trips", name="Trips")

_TOAST_HIDDEN = {"position": "fixed", "bottom": "20px", "right": "20px",
                 "zIndex": 9999, "display": "none"}
_TOAST_VISIBLE = {**_TOAST_HIDDEN, "display": "block"}
_EMPTY_TEXT = "No trips yet. Create one with '+ New Trip'."


def _trips_children():
    trips = fetch_trips()
    if not trips:
        return html.P(_EMPTY_TEXT, className="text-muted")
    active = get_active_trip()
    active_id = active["id"] if active else None
    return [_trip_card(t, active=(t["id"] == active_id)) for t in trips]


def _fmt_range(start, end):
    if not start:
        return "No expenses yet"
    if start == end:
        return start
    return f"{start}  →  {end}"


def _trip_card(trip: dict, active: bool = False):
    date_range = _fmt_range(trip["start_date"], trip["end_date"])
    return dbc.Card(
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    html.H6([trip["name"],
                             dbc.Badge("Active: Apple Pay goes here", color="success",
                                       className="ms-2 align-middle")
                             if active else None], className="mb-1 fw-semibold"),
                    html.Small(date_range, className="text-muted"),
                ], md=6),
                dbc.Col([
                    html.Div(f"€{trip['total']:.2f}", className="fw-semibold text-end"),
                    html.Small(f"{trip['count']} expense{'s' if trip['count'] != 1 else ''}",
                               className="text-muted d-block text-end"),
                ], md=3),
                dbc.Col([
                    dbc.Button("End trip" if active else "Set active",
                               id={"type": "active-trip-btn", "index": trip["id"]},
                               color="outline-secondary", size="sm", className="me-1"),
                    dbc.Button("Open", id={"type": "open-trip-btn", "index": trip["id"]},
                               size="sm", className="me-1",
                               style={"color": "#e11d48", "borderColor": "#e11d48",
                                      "backgroundColor": "transparent"}),
                    dbc.Button("✕", id={"type": "del-trip-btn", "index": trip["id"]},
                               color="outline-danger", size="sm"),
                ], md=3, className="d-flex align-items-center justify-content-end"),
            ], align="center"),
        ]),
        className="mb-3",
        style={"borderLeft": "3px solid #e11d48", "borderRadius": "8px"},
    )


layout = html.Div([
    dcc.Location(id="trips-location", refresh=True),
    dcc.Store(id="pending-delete-trip-id"),
    dcc.Store(id="trips-last-deleted"),
    html.Div(
        id="trips-undo-toast",
        style=_TOAST_HIDDEN,
        children=dbc.Alert(
            [
                html.Span(id="trips-undo-text", className="me-3 small"),
                dbc.Button("Undo", id="trips-undo-btn", size="sm", n_clicks=0,
                           style={"backgroundColor": "#e11d48", "borderColor": "#e11d48",
                                  "color": "#fff"}),
            ],
            color="dark",
            className="d-flex align-items-center mb-0 py-2 shadow",
        ),
    ),
    dbc.Row([
        dbc.Col(html.H4("Trips", className="mb-0"), width="auto"),
        dbc.Col(
            dbc.Button("+ New Trip", id="new-trip-btn", size="sm", n_clicks=0,
                       style={"backgroundColor": "#e11d48", "borderColor": "#e11d48", "color": "#fff"}),
            width="auto", className="ms-auto",
        ),
    ], align="center", className="mb-4"),

    html.Div(id="trips-list"),

    dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("New Trip")),
        dbc.ModalBody([
            dbc.Label("Trip name"),
            dbc.Input(id="new-trip-name", placeholder='e.g. "Barcelona May 2026"', type="text"),
            html.Div(id="new-trip-name-error", className="text-danger small mt-1"),
        ]),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="new-trip-cancel", color="secondary", n_clicks=0),
            dbc.Button("Create", id="new-trip-create", n_clicks=0,
                       style={"backgroundColor": "#e11d48", "borderColor": "#e11d48", "color": "#fff"}),
        ]),
    ], id="new-trip-modal", is_open=False),

    dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Delete trip?")),
        dbc.ModalBody(html.Div(id="del-trip-modal-body")),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="confirm-del-trip-cancel", color="secondary", n_clicks=0),
            dbc.Button("Delete", id="confirm-del-trip-btn", color="danger", n_clicks=0),
        ]),
    ], id="confirm-delete-trip-modal", is_open=False),
])


@callback(
    Output("trips-list", "children"),
    Input("trips-location", "pathname"),
)
def refresh_trips(_):
    return _trips_children()


@callback(
    Output("new-trip-modal", "is_open"),
    Output("new-trip-name", "value"),
    Output("new-trip-name-error", "children", allow_duplicate=True),
    Input("new-trip-btn", "n_clicks"),
    Input("new-trip-cancel", "n_clicks"),
    State("new-trip-modal", "is_open"),
    prevent_initial_call=True,
)
def toggle_modal(open_clicks, cancel_clicks, is_open):
    ctx = dash.callback_context
    if not ctx.triggered:
        return is_open, dash.no_update, dash.no_update
    if ctx.triggered_id == "new-trip-btn":
        return True, "", ""
    return False, "", ""

@callback(
    Output("new-trip-modal", "is_open", allow_duplicate=True),
    Output("new-trip-name-error", "children", allow_duplicate=True),
    Input("new-trip-create", "n_clicks"),
    State("new-trip-name", "value"),
    prevent_initial_call=True,
)
def validate_and_close(n_clicks, name):
    if not name or not name.strip():
        return True, "Trip name cannot be empty."
    return False, ""


DOUBLE_CLICK_SECONDS = 5      # a trip with the same name created this recently is a double click
_CREATE_LOCK = threading.Lock()


@callback(
    Output("trips-location", "href"),
    Input("new-trip-create", "n_clicks"),
    State("new-trip-name", "value"),
    prevent_initial_call=True,
)
def create_and_redirect(n_clicks, name):
    if not n_clicks or not name or not name.strip():
        return dash.no_update
    name = name.strip()
    with _CREATE_LOCK:        # a double click must not create the trip twice
        just_made = next((t for t in fetch_trips()
                          if t["name"] == name and is_recent(t["created_at"], DOUBLE_CLICK_SECONDS)), None)
        tid = just_made["id"] if just_made else create_trip(name)
    return f"/trip?id={tid}"


@callback(
    Output("confirm-delete-trip-modal", "is_open"),
    Output("del-trip-modal-body", "children"),
    Output("pending-delete-trip-id", "data"),
    Input({"type": "del-trip-btn", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def open_del_trip_modal(n_clicks_list):
    ctx = dash.callback_context
    if not ctx.triggered:
        return dash.no_update, dash.no_update, dash.no_update
    for trigger in ctx.triggered:
        if trigger["value"]:
            tid = json.loads(trigger["prop_id"].split(".")[0])["index"]
            trips = fetch_trips()
            trip = next((t for t in trips if t["id"] == tid), None)
            name = trip["name"] if trip else f"trip #{tid}"
            body = ["Delete ", html.Strong(name),
                    "? Its expenses go with it. You can undo this right after."]
            return True, body, tid
    return dash.no_update, dash.no_update, dash.no_update


@callback(
    Output("confirm-delete-trip-modal", "is_open", allow_duplicate=True),
    Output("trips-list", "children", allow_duplicate=True),
    Output("trips-undo-toast", "style"),
    Output("trips-undo-text", "children"),
    Output("trips-last-deleted", "data"),
    Input("confirm-del-trip-btn", "n_clicks"),
    Input("confirm-del-trip-cancel", "n_clicks"),
    State("pending-delete-trip-id", "data"),
    prevent_initial_call=True,
)
def handle_del_trip_confirm(confirm_clicks, cancel_clicks, tid):
    """Delete (hide) the trip and offer to undo it; deleting is soft, nothing is removed."""
    ctx = dash.callback_context
    if ctx.triggered_id == "confirm-del-trip-btn" and confirm_clicks and tid:
        trip = fetch_trip(tid)
        name = trip["name"] if trip else f"trip #{tid}"
        delete_trip(tid)
        return (False, _trips_children(), _TOAST_VISIBLE, f"Deleted trip: {name}",
                {"id": tid, "name": name})
    return False, dash.no_update, dash.no_update, dash.no_update, dash.no_update


@callback(
    Output("trips-list", "children", allow_duplicate=True),
    Output("trips-undo-toast", "style", allow_duplicate=True),
    Output("trips-last-deleted", "data", allow_duplicate=True),
    Input("trips-undo-btn", "n_clicks"),
    State("trips-last-deleted", "data"),
    prevent_initial_call=True,
)
def undo_trip_delete(n_clicks, last_deleted):
    """Bring back the most recently deleted trip with all its expenses."""
    if not n_clicks or not last_deleted:
        return dash.no_update, dash.no_update, dash.no_update
    restore_trip(last_deleted["id"])
    return _trips_children(), _TOAST_HIDDEN, None


@callback(
    Output("trips-location", "href", allow_duplicate=True),
    Input({"type": "open-trip-btn", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def handle_open(n_clicks_list):
    ctx = dash.callback_context
    if not ctx.triggered:
        return dash.no_update
    for trigger in ctx.triggered:
        if trigger["value"]:
            tid = json.loads(trigger["prop_id"].split(".")[0])["index"]
            return f"/trip?id={tid}"
    return dash.no_update


@callback(
    Output("trips-list", "children", allow_duplicate=True),
    Input({"type": "active-trip-btn", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def toggle_active_trip(n_clicks_list):
    """Make a trip the one Apple Pay expenses go to, or end it if it already is."""
    ctx = dash.callback_context
    for trigger in ctx.triggered:
        if trigger["value"]:
            tid = json.loads(trigger["prop_id"].split(".")[0])["index"]
            active = get_active_trip()
            set_active_trip(None if active and active["id"] == tid else tid)
            return _trips_children()
    return dash.no_update
