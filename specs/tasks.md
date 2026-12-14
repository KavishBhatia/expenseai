# Tasks

**Last refreshed**: 2026-11-23. The original CSV-era task list (T001–T028) is in git history; all of it shipped or was superseded by the SQLite/Dash rewrite.

**Status key**: `[x]` = complete, `[ ]` = remaining

## Shipped

- [x] SQLite persistence with idempotent migrations (`db.py`)
- [x] ADK agent with auto-categorisation, merchant extraction and relative-date resolution (`agent.py`, `tools.py`)
- [x] Dash multi-page app and dashboard charts (`app.py`, `pages/`, `charts.py`)
- [x] Sub-expense line items
- [x] CSV import with auto-detection and per-row errors
- [x] Receipt scanning with date confirmation and API error handling
- [x] Rule-based categoriser with Gemini fallback (`categoriser.py`)
- [x] History page: search, edit, delete with undo
- [x] Duplicate detection (chat and trips)
- [x] Budgets with dashboard progress and alerts
- [x] Trips (separate DB, list/detail, CSV import, edit)
- [x] Daily backup to Google Drive and local
- [x] Recurring expenses: page, automatic catch-up generation, monthly cost summary
- [x] Dashboard hides recurring expenses by default with an "Include recurring expenses" switch (budgets always count them)
- [x] History marks recurring expenses with a badge and has a Show filter (all / only recurring / hide recurring), also applied to the CSV export
- [x] Merchant normalisation and recognised merchants (Action, Tedi, Woolworth, Amazon, Rossmann, Kaufland)
- [x] Refresh `specs/` and `README.md` to match the current app

## Remaining

### Gemini unavailable (chat)
- [x] Offline rules parse store, purpose, amount, date and category (`offline_rules.py`)
- [x] Optional Groq (open models) backup extraction over HTTPS, with a visible failure reason (`backup_llm.py`)
- [x] Orchestrated save with duplicate check and `source` flag (`fallback.py`)
- [x] History notice and **Re-check with Gemini** (strict mode; hand-edited rows are never overwritten)
- [x] `app.py` loads `.env`; `httpx` and `python-dotenv` declared in `pyproject.toml`
- [ ] Same fallback for CSV import categorisation and receipt scanning (out of scope for now)

### Test coverage
- [x] Tests for `categoriser.py` (rule match, Gemini fallback, chunking) in `tests/test_categoriser.py`
- [x] Tests for `scripts/backup_db.py` in `tests/test_backup_script.py`
- [x] Tests for `pages/*` callbacks (`tests/test_pages_*.py`: dashboard, history, backup, budgets, trips, trip_detail, scan_receipt, import_csv, add_expense)
- [x] Budget progress/threshold tests (dashboard) and more `agent_bridge` tests

### Design cleanups
- [x] Soft delete with an Undo toast for trip expenses and whole trips (like the main expenses)
- [x] DB paths are anchored to the project root (with `EXPENSE_DB_PATH` / `TRIPS_DB_PATH` overrides) and the test suite uses temporary databases
- [x] Schema version table: decided to skip for now (idempotent migrations are cheap and self-heal data on every start; revisit if they become slow or risky)
- [x] Recompute the agent's "today" per request (`_instruction_provider` in `agent.py`)

### Bugs found by the new tests (not yet fixed)
- [x] Dashboard monthly view: clicking a month point (`MM/YYYY`) showed only the 1st of that month; it now lists the whole month, with a Date column (`show_day_detail` / `_parse_chart_label` in `pages/dashboard.py`)
- [x] After an agent error, Add Expense reported the wrong expense as saved (date-sorted list); now picks the newest by id (`pages/add_expense.py`)
- [x] Main CSV import crashed on non-UTF-8 files (e.g. Latin-1 from German Excel); both importers now share `csv_io.read_csv_bytes` (UTF-8/BOM, Windows-1252, Latin-1, delimiter detection)
- [x] Backup page could show a stray file such as `expenses_manual.db` as the latest backup; only dated names count now
- [x] The chat fallback matched keywords as substrings ("business lunch" became Commute); replaced by whole-word `offline_rules.infer_category`
- [x] "1 transactions" wording on the dashboard drill-down (now "1 transaction")
- [x] Weekly groceries trend chart showed "Chart error: SVD did not converge" with only one week of grocery data; the trend line is now drawn only from two weekly points (PR #46)
- [x] Failed CSV rows are numbered by their line in the file; amounts with thousands separators (`1,234.50`, `1.234,50`) are parsed by both importers (`csv_io.parse_amount`)

## Online deployment (2026-12)
- [x] Run settings from the environment, `/healthz`, Dockerfile + compose + Caddy (PR #52)
- [x] Username + password login with lockout and a closed-by-default guard (PR #53)
- [x] Server guide, Linux-ready backup script, Backup page follows the configured paths (PR #54)
- [x] App running on an Oracle Always Free VM with HTTPS and the login
- [x] Existing data moved and verified on the server (row counts match)
- [x] Nightly cron backup installed and a backup run verified (local copy and Google Drive upload)
- [ ] One test restore from a backup on the server (deploy guide, section 8)
- [x] Deploy hardening: `APP_ENV=production` forced in compose, Caddy security headers and 25MB body limit, log rotation, `TZ=Europe/Berlin` (deploy guide, 'Applying hardening to a running server')
- [x] Documentation refresh: deploy guide lessons, security and operations, phone usage
- [x] Apple Pay shortcut: token-protected `POST /api/expense` that reuses the chat pipeline (`docs/ios-shortcut.md`)
- [x] Restore tested on the server (check, swap with a `pre-restore` copy, app verified); deploy guide section 8 corrected (`sudo`, placeholder, what a restore loses)
- [x] Shortcut endpoint live and answering `added` from curl
- [ ] Real Apple Pay payment through the Shortcut on the phone; update `docs/ios-shortcut.md` with the working Shortcut (name prompt, amount format)

## Review fixes and phone layouts (2026-12)
- [x] Whole-app review (data layer, pages, security, deploy) with every finding verified before fixing
- [x] Input safety (PR #68): confirmed, strict "Re-categorise all"; validation on save (amount > 0, ISO date, known category in chat/CSV paths, cents); duplicate check ignores deleted rows; receipt discount lines allowed; a bad legacy `expenses.csv` row no longer stops start-up
- [x] Spreadsheet-safe History export with BOM; trip CSV import without duplicates and with skip reasons (PR #69)
- [x] Extending an ended recurring item's end date no longer back-fills (PR #70)
- [x] Double-click guards (recurring, trips, receipts) and a multi-item undo toast with per-entry expiry (PR #71)
- [x] Phone layouts: Add Expense, History (cards, one-row filters, search icon), Dashboard, Budgets sliders, Recurring cards (PR #72), Trip detail cards (PR #73); teal theme; Scan Receipt buttons (PR #74)
- [ ] Check the recent pages on a real phone after a redeploy (search icon, card buttons, undo toast)
- [x] CI/CD: `.github/workflows/ci.yml` tests every PR and deploys the tested commit after a merge to `main` over SSH (forced-command deploy key, pinned host key, health check with rollback, `scripts/deploy_server.sh`); one-time setup in the deploy guide
- [x] One-time CI/CD setup on the server and in GitHub (deploy key, `production` environment, secrets, `DEPLOY_ENABLED=true`, branch protection on `main`); first automatic and manual deploys checked (PRs #78, #79)
- [ ] Merchant aliases (bank name -> your own name) once Apple Pay names have been seen
- [ ] Left out on purpose: bank CSV import details ("nan" merchant, merchant-less duplicates, signed amounts); offline parser quirks ("spent on 12.50 pizza"; an unknown shop without "at", like "9,18 Sanjha Punjab", gets no merchant, so the Shortcut guide says to send "Amount at Merchant"; a careful rule for capitalised leftovers was considered and not built); SQLite WAL and busy timeout; "Recent expenses" ordered by id; a lone "—" line on trip cards without a description

## Monitoring (2026-12)
- [x] README badges for CI, tests, stack and infrastructure (PR #80)
- [x] `GET /metrics` (Prometheus format): model that answered, request time, expenses by source, blocked duplicates, newest backup file time; hidden from the public (404 through Caddy and the app), optional `METRICS_TOKEN` (PR #81)
- [x] Optional Grafana Alloy container sends the metrics to Grafana Cloud: off unless `COMPOSE_PROFILES=metrics`, own variables only, 192 MB cap, config checked with `alloy validate` (PR #82)
- [x] Grafana dashboard file and the `ExpenseAIScrapeDown` alert rule (down or missing for 10 minutes); import steps in the deploy guide; alert fired and the email arrived in a real test (PRs #83, #84)
- [x] Counters start at 0 so the first event after a restart counts; Shortcut requests counted by outcome; counting can never change a response (PR #85)
- [x] Shortcut guide: send "Amount at Merchant", show the server's answer, troubleshooting by dashboard panel (PR #86)
- [x] Real Apple Pay payments (Edeka, Netto) saved through the Shortcut with the merchant popup; working setup in `docs/ios-shortcut.md`
- [ ] Check once that `at` between amount and a NEW shop name saves the merchant (the two real payments were known shops)
- [x] Backup alert: `scripts/backup_db.py` writes `last_success.txt` only after local copies and Drive uploads worked; the app exposes it as `expenseai_last_backup_success_timestamp`; the rule `ExpenseAIBackupMissing` emails when it is older than 26 hours (a deploy's safety copy or `--local` run cannot hide a failed upload)
- [x] After deploying the backup alert: ran the backup once by hand so the marker exists, imported the alerts file again in Grafana, and the new rule shows Normal (2026-12-14)
- [ ] Optional: prove the backup alert emails, for example by lowering the 93600 threshold in the rule for a few minutes, then putting it back
- [ ] Renew the Grafana access token before it expires (Grafana Cloud, Access Policies), then change `GRAFANA_CLOUD_TOKEN` on the server
- [ ] Consider a shorter alert wait (5 instead of 10 minutes) if 15 minutes to an email is too slow

## Sharing (2026-12)
- [x] Repository renamed to `expenseai`, with a description and topics; README refreshed and README facts checked by tests (PRs #90, #91)
- [x] LinkedIn series: five posts drafted; drafts and images stay local and are not tracked by git (`docs/linkedin/` is ignored); Post 1 published
- [ ] Publish Posts 2 to 5 (one every 2 to 3 days), updating the test count in Post 4 on the day
- [ ] dev.to article (about 1,200 to 1,800 words): the fallback chain, tests and mutation checks, running it for free with monitoring; outline first, written in the author's own words
