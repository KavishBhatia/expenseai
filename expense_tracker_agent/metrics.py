"""Prometheus metrics for the app: GET /metrics, scraped by a local agent, never by the public.

Labels only take values from fixed lists below, so user input can never create new series
or leak into the output. The app runs one gunicorn worker, so a plain registry is enough.
"""
import hmac
import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Mapping, Optional

from flask import Flask, Response, request
from prometheus_client import (CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram,
                               generate_latest)
from prometheus_client.core import GaugeMetricFamily

from expense_tracker_agent.paths import BACKUP_SUCCESS_MARKER

log = logging.getLogger(__name__)


def _safely(action) -> None:
    try:
        action()
    except Exception:       # a counter problem must never break a request
        log.exception("metrics: could not record a value")


PROVIDERS = ("gemini", "groq", "offline")
ROUTES = ("chat", "api_expense")
SOURCES = ("manual", "ai_chat", "chat_offline", "chat_backup_ai", "chat_reviewed", "apple_pay",
           "csv_import", "receipt_scan", "recurring")
SHORTCUT_STATUSES = ("added", "duplicate", "error", "unauthorized", "bad_request", "locked")
MIN_TOKEN_LENGTH = 32
BACKUP_GLOB = "expenses_*.db"


class _BackupCollector:
    """Reads the newest expenses backup's time at scrape time, so no job has to report it."""

    def __init__(self, backup_dir):
        self._dir = backup_dir

    def collect(self):
        newest = 0.0
        try:
            directory = self._dir() if callable(self._dir) else self._dir
            newest = max((f.stat().st_mtime for f in Path(directory).glob(BACKUP_GLOB)), default=0.0)
        except OSError:
            newest = 0.0
        gauge = GaugeMetricFamily("expenseai_newest_backup_file_timestamp",
                                  "Unix time of the newest expenses backup file (0 = none); a file is not proof the backup finished")
        gauge.add_metric([], newest)
        yield gauge


class _BackupSuccessCollector:
    """Time of the last fully successful nightly backup, from the marker scripts/backup_db.py writes.

    Unlike the file time above, it is written only after the local copies AND the Drive uploads worked."""

    def __init__(self, backup_dir):
        self._dir = backup_dir

    def collect(self):
        stamp = 0.0
        try:
            directory = self._dir() if callable(self._dir) else self._dir
            stamp = float((Path(directory) / BACKUP_SUCCESS_MARKER).read_text().strip())
        except (OSError, ValueError):       # no marker yet, or a broken one: no success to report
            stamp = 0.0
        gauge = GaugeMetricFamily("expenseai_last_backup_success_timestamp",
                                  "Unix time of the last fully successful backup run (0 = none yet)")
        gauge.add_metric([], stamp)
        yield gauge


class _ExpenseRowsCollector:
    """Saved rows per source, read from the database at scrape time.

    A counter in memory starts again at every restart and Prometheus has to estimate around it.
    This number comes from the database, so the dashboard can subtract it exactly."""

    def collect(self):
        from expense_tracker_agent import db        # late: db imports this module
        try:
            counts = db.expense_rows_by_source()
        except Exception:                           # a locked or missing database must not break the scrape
            log.exception("metrics: could not count saved rows")
            return
        gauge = GaugeMetricFamily("expenseai_expense_rows",
                                  "Saved expenses per source, including deleted ones (the database total)",
                                  labels=["source"])
        merged = {source: 0 for source in SOURCES + ("other",)}
        for source, n in counts.items():
            merged[source if source in SOURCES else "other"] += n
        for source, n in merged.items():
            gauge.add_metric([source], n)
        yield gauge


class _TripRowsCollector:
    """Saved trip expenses (one total, no trip names), read from trips.db at scrape time."""

    def collect(self):
        from expense_tracker_agent import trip_db   # late, like the rows collector above
        try:
            count = trip_db.count_all_trip_expense_rows()
        except Exception:                           # a locked or missing database must not break the scrape
            log.exception("metrics: could not count saved trip rows")
            return
        gauge = GaugeMetricFamily("expenseai_trip_expense_rows",
                                  "Saved trip expenses, including deleted ones (the database total)")
        gauge.add_metric([], count)
        yield gauge


class Metrics:
    def __init__(self, registry: CollectorRegistry, backup_dir):
        self.registry = registry
        self._replies = Counter("expenseai_chat_replies", "Chat replies by the model that produced them",
                                ["provider"], registry=registry)
        self._seconds = Histogram("expenseai_request_seconds", "Time to handle a request",
                                  ["route"], registry=registry)
        self._added = Counter("expenseai_expenses_added", "Expenses saved, by source",
                              ["source"], registry=registry)
        self._duplicates = Counter("expenseai_duplicate_blocked", "Possible duplicates that were not saved",
                                   registry=registry)
        self._shortcut = Counter("expenseai_shortcut_requests", "Apple Pay Shortcut requests, by outcome",
                                 ["status"], registry=registry)
        self._ai_chat_as: Optional[str] = None
        registry.register(_BackupCollector(backup_dir))
        registry.register(_BackupSuccessCollector(backup_dir))
        registry.register(_ExpenseRowsCollector())
        registry.register(_TripRowsCollector())
        self._start_at_zero()

    def _start_at_zero(self) -> None:
        """Create every label combination now. A counter that first appears at 1 has no earlier
        sample, so Prometheus' increase() would miss that first event after each restart."""
        for provider in PROVIDERS:
            self._replies.labels(provider)
        for route in ROUTES:
            self._seconds.labels(route)
        for source in SOURCES + ("other",):
            self._added.labels(source)
        for status in SHORTCUT_STATUSES:
            self._shortcut.labels(status)

    # Counting must never change what a user or the iPhone Shortcut gets back: none of these
    # methods raises. An unknown label value is not counted as itself (so labels stay bounded).

    def chat_reply(self, provider: str) -> None:
        if provider not in PROVIDERS:
            log.warning("metrics: unknown provider ignored")
            return
        _safely(lambda: self._replies.labels(provider).inc())

    @contextmanager
    def timed(self, route: str):
        if route not in ROUTES:
            log.warning("metrics: unknown route not timed")
            yield
            return
        start = time.perf_counter()
        try:
            yield
        finally:
            _safely(lambda: self._seconds.labels(route).observe(time.perf_counter() - start))

    def expense_added(self, source: str) -> None:
        if source == "ai_chat" and self._ai_chat_as:
            source = self._ai_chat_as
        _safely(lambda: self._added.labels(source if source in SOURCES else "other").inc())

    @contextmanager
    def count_ai_chat_as(self, source: str):
        """Count rows the agent saves as `ai_chat` under `source` while inside the block.

        The Apple Pay Shortcut lets the agent save rows and relabels them afterwards, and a
        counter cannot be moved later. Only for code that runs alone with the agent.
        """
        self._ai_chat_as = source
        try:
            yield
        finally:
            self._ai_chat_as = None

    def shortcut_request(self, status: str) -> None:
        if status not in SHORTCUT_STATUSES:
            log.warning("metrics: unknown shortcut status counted as error")
            status = "error"
        _safely(lambda: self._shortcut.labels(status).inc())

    def duplicate_blocked(self) -> None:
        _safely(self._duplicates.inc)


def _default_backup_dir():
    from expense_tracker_agent.paths import backup_dir
    return backup_dir()


REGISTRY = CollectorRegistry()
METRICS = Metrics(REGISTRY, backup_dir=_default_backup_dir)


class MetricsConfigError(RuntimeError):
    pass


def init_metrics(server: Flask, metrics: Optional[Metrics] = None,
                 env: Optional[Mapping[str, str]] = None) -> None:
    """Add GET /metrics.

    A request that came through the proxy (it has X-Forwarded-For) always gets 404. If
    METRICS_TOKEN is set, the scraper must also send it as a Bearer token.
    """
    target = metrics or METRICS
    env = os.environ if env is None else env
    token = env.get("METRICS_TOKEN", "").strip()
    if token and len(token) < MIN_TOKEN_LENGTH:
        raise MetricsConfigError(f"METRICS_TOKEN must be at least {MIN_TOKEN_LENGTH} characters "
                                 "(create one with scripts/make_token.py)")

    def view():
        if request.headers.get("X-Forwarded-For"):
            return Response("not found", status=404, mimetype="text/plain")
        if token:
            scheme, _, given = request.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
                return Response("unauthorized", status=401, mimetype="text/plain")
        return Response(generate_latest(target.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    server.add_url_rule("/metrics", "metrics", view, methods=["GET"])
