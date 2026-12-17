# ExpenseAI

[![CI](https://img.shields.io/github/actions/workflow/status/KavishBhatia/expenseai/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/KavishBhatia/expenseai/actions/workflows/ci.yml)
![Tests](https://img.shields.io/badge/tests-1554%20passed-brightgreen?style=flat-square)
<!-- The tests badge is a fixed number. Update it by hand when the count changes. -->

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Dash](https://img.shields.io/badge/Dash-Plotly-119DFF?style=flat-square&logo=plotly&logoColor=white)
![Google ADK](https://img.shields.io/badge/Google%20ADK-Gemini-4285F4?style=flat-square&logo=google&logoColor=white)
![Groq](https://img.shields.io/badge/Groq-fallback%20LLM-F55036?style=flat-square)
![Apple Shortcuts](https://img.shields.io/badge/Apple-Shortcuts-000000?style=flat-square&logo=apple&logoColor=white)

![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)
![Caddy](https://img.shields.io/badge/Caddy-HTTPS-1F88C0?style=flat-square&logo=caddy&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-metrics-E6522C?style=flat-square&logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-dashboard-F46800?style=flat-square&logo=grafana&logoColor=white)

A personal expense tracker you talk to. Type `€9.49 at Edeka` and it logs the date, merchant and category. It also imports CSV history, scans receipts, tracks trips, budgets and recurring costs, and shows it all in a dashboard that works on a phone.

It runs on your laptop, or on a small server behind a login so you can add expenses from anywhere. When the AI is down, it keeps working: Gemini, then Groq, then built-in offline rules.

<p>
  <img src="docs/images/dashboard-desktop.png" alt="Dashboard on desktop" width="52%">
  <img src="docs/images/dashboard-phone.png" alt="Dashboard on a phone" width="20%">
  <img src="docs/images/history-phone.png" alt="History on a phone" width="20%">
</p>

*Screenshots use demo data.*

**Contents:** [Features](#features) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Configuration](#configuration) · [Login](#login) · [Running online](#running-online) · [Project structure](#project-structure) · [Tests](#tests)

## Features

| Page | What it does |
|------|-------------|
| **Dashboard** | KPI cards, daily and weekly trend, category donut, top merchants, heatmap. Click a bar to see that day's transactions. Recurring costs are hidden by default so everyday spending stays readable; a switch shows them. Monthly budget progress bars. Deleting an expense shows an **Undo** toast (up to 20 deletions, 10 seconds each). |
| **Add Expense** | Chat with a Gemini agent: "€9.49 at Edeka on 10/06" just works. Pick a date or leave it blank for today. Works without Gemini too, see [When Gemini is unavailable](#when-gemini-is-unavailable). |
| **Import CSV** | Upload a CSV (UTF-8 or German Excel, comma or semicolon), auto-detect columns (DD/MM/YYYY, amounts like 1.234,50), preview, then import. Invalid rows are listed with the reason. **Re-categorise all** asks for confirmation and never overwrites real categories when Gemini fails. |
| **Scan Receipt** | Upload a receipt photo; Gemini Vision extracts merchant, total and line items (including discount lines) into an editable table before saving. |
| **History** | Search (behind a magnifier icon on phones), per-category averages, edit and delete. **Export CSV** opens cleanly in Excel and Sheets (formula-looking text is quoted, UTF-8 BOM for umlauts and €). A notice offers to re-check expenses saved while Gemini was down. |
| **Trips** | A separate ledger per trip: add by hand or import CSV, edit, duplicate detection, daily chart, undo on delete. Re-importing the same file does not double rows. Mark one trip **active** and Apple Pay expenses go to it until you end the trip. |
| **Budgets** | A monthly limit per category, with progress bars and alerts on the Dashboard. |
| **Recurring** | Rent, subscriptions and insurance are added automatically every week, month or year, with catch-up after downtime. Shows the normalised monthly cost next to real spending. Pause, resume, edit or end any time. |
| **Backup** | Nightly backup of both databases, locally and to Google Drive. |
| **Apple Pay Shortcut** | An iOS Shortcut adds an expense right after a payment: `POST /api/expense` with its own token. A small popup asks for the shop name, and the text sent is `Amount at Merchant`. Used with real payments. See [docs/ios-shortcut.md](docs/ios-shortcut.md). Amounts arrive as spending; refunds are added or deleted by hand. |
| **Phone layout** | Every page works on a phone: tables become cards, buttons stay reachable, the chat box fits the screen. |
| **Safety nets** | Nothing invalid is saved (amount above 0 and rounded to cents, `YYYY-MM-DD` date, known category). The duplicate check ignores deleted rows. A double click on Save never creates two rows. |
| **Login** | Optional username and password for every page and callback, with lockout after repeated failures. Required when running online. |

## How it works

```mermaid
flowchart LR
    U["Chat: 12.50 Edeka"] --> G["Gemini 2.5 Flash<br/>(Google ADK agent)"]
    G -- "down or rate-limited" --> Q["Groq<br/>(open-weight model, optional)"]
    Q -- "fails or no key" --> R["Offline rules<br/>(no network)"]
    G --> DB[("SQLite<br/>expenses.db · trips.db")]
    Q --> DB
    R -- "saved and flagged" --> DB
```

- **Frontend:** [Plotly Dash](https://dash.plotly.com/) with Dash Bootstrap Components, a teal theme and a mobile-first CSS layer.
- **AI:** Google Gemini 2.5 Flash through [Google ADK](https://google.github.io/adk-docs/) for chat, categorisation and receipt scanning. Optional Groq backup. Offline rules as the last resort.
- **Data:** SQLite, created on first run, no setup. Amounts, dates and categories are validated on every write path.
- **Online:** Docker, gunicorn with one worker (the chat session and the recurring scheduler live in memory), Caddy for automatic HTTPS and security headers.

### When Gemini is unavailable

If the Gemini call fails (rate limit, outage, bad key), the chat still saves your expense:

1. **Backup AI (optional):** with `GROQ_API_KEY` set, the message goes to Groq to extract store, purpose, amount, category and date. **Privacy:** only the text you typed and today's date are sent, never your stored expenses, and only when Gemini has failed.
2. **Offline rules:** with no key, or if Groq fails too, built-in rules read messages like `€9.49 at Edeka for milk`, `Aldi for pink sweater 12,50` or `bei Rewe 12,50`. Unusual phrasing becomes *Miscellaneous*.

Expenses saved this way are flagged (`source` = `chat_backup_ai` / `chat_offline`). When Gemini is back, open **History** and click **Re-check with Gemini**; only flagged rows are re-categorised, and rows you edited yourself are left alone. Duplicates are blocked while offline. Sub-items and spending questions need Gemini. CSV import and receipt scanning are unchanged.

## Quick start

```bash
git clone https://github.com/KavishBhatia/expenseai.git
cd expenseai

curl -LsSf https://astral.sh/uv/install.sh | sh   # if uv is not installed
uv sync --dev                                      # creates .venv

cp .env.example .env                               # then set GOOGLE_API_KEY in .env
uv run python app.py
```

Open [http://localhost:8050](http://localhost:8050). Get a free Gemini key at [aistudio.google.com](https://aistudio.google.com/). Real environment variables take precedence over `.env`.

The databases (`expenses.db`, `trips.db`) are created in the project folder on first launch, whichever directory you start from.

## Configuration

All settings are environment variables (in `.env` or the shell). Only `GOOGLE_API_KEY` is needed to start.

| Variable | Purpose |
|---|---|
| `GOOGLE_API_KEY` | Gemini key (chat, categorising, receipt scanning) |
| `GROQ_API_KEY`, `GROQ_MODEL` | Optional backup AI when Gemini fails (default model `openai/gpt-oss-20b`) |
| `HOST`, `PORT` | Server address (default `127.0.0.1:8050`) |
| `APP_DEBUG` | `1` enables Flask debug and auto-reload (off by default) |
| `EXPENSE_DB_PATH`, `TRIPS_DB_PATH` | Keep the databases somewhere else; the backup script honours them too |
| `APP_ENV`, `APP_USERNAME`, `APP_PASSWORD_HASH`, `SECRET_KEY` | Login, see below |
| `API_TOKEN` | Optional token for the Apple Pay Shortcut endpoint |
| `METRICS_TOKEN` | Optional (32+ characters): the scraper must then send it as a Bearer token to read `/metrics` |
| `COMPOSE_PROFILES`, `GRAFANA_CLOUD_URL`, `GRAFANA_CLOUD_USER`, `GRAFANA_CLOUD_TOKEN` | Optional: `COMPOSE_PROFILES=metrics` starts the Grafana Alloy container, which sends the metrics to Grafana Cloud with these three values (see `docs/deploy-oracle.md`) |

`GET /healthz` returns `{"status": "ok"}` for uptime checks.

`GET /metrics` serves Prometheus metrics (which model answered, request times, saved expenses per source and saved trip expenses (counted from the databases, so restarts do not change them), Apple Pay Shortcut requests by outcome, newest backup file time, last fully successful backup time). It answers only a local scraper: through the proxy it returns 404, and Caddy blocks it as well. An optional Grafana Alloy container can send these metrics to Grafana Cloud, where `docs/grafana/` has a ready dashboard and an email alert for "app stopped reporting" (see `docs/deploy-oracle.md`, "Metrics").

## Login

Set `APP_USERNAME`, `APP_PASSWORD_HASH` and `SECRET_KEY` and every page and callback needs a login. Create them with `uv run python scripts/hash_password.py` (it asks for the password, which is never stored; keep the single quotes it prints). Five wrong attempts lock that address out for 15 minutes. With `APP_ENV=production` the app refuses to start without these values. Without credentials (the laptop default) the app stays open. A **Log out** link is in the tools drawer.

Do not set `APP_ENV=production` on the laptop: the Secure cookie would break login over plain `http://localhost`. To change the password, make a new hash, replace `APP_PASSWORD_HASH` and restart; all sessions end.

## Running online

The repo has a `Dockerfile`, a `docker-compose.yml` with Caddy for HTTPS, and keeps data in `./data`. `docker-compose.yml` forces `APP_ENV=production` and `TZ=Europe/Berlin`, so the app can never start without a login. On a Linux server run `mkdir -p data && sudo chown 1000:1000 data` before the first `docker compose up` (the container runs as uid 1000). Updates are automatic: every pull request runs the tests, and a merge to `main` deploys the tested commit over SSH (GitHub Actions, see the deploy guide); by hand it is `git pull && docker compose up -d --build`.

| Guide | Covers |
|---|---|
| [docs/deploy-oracle.md](docs/deploy-oracle.md) | Oracle Always Free VM, free HTTPS name, `.env`, moving your data, nightly backups with Google Drive, restore, updates and the automatic deploy |
| [docs/security-and-operations.md](docs/security-and-operations.md) | What is protected and what is not, routine upkeep, what to do when something is wrong |
| [docs/phone-usage.md](docs/phone-usage.md) | Opening the app on a phone, home-screen shortcut, what the messages mean |
| [docs/ios-shortcut.md](docs/ios-shortcut.md) | Adding expenses after Apple Pay with an iOS Shortcut |

Once the app runs online, add expenses there only; a second copy on the laptop would drift apart.

## Project structure

```
expenseai/
├── app.py                      # Dash entry point (login, /healthz, undo toast)
├── pages/                      # One module per page
│   ├── dashboard.py  add_expense.py  history.py  import_csv.py  scan_receipt.py
│   └── budgets.py  recurring.py  backup.py  trips.py  trip_detail.py
├── expense_tracker_agent/      # Backend package
│   ├── agent.py  agent_bridge.py   # ADK root agent and the sync bridge from Dash
│   ├── tools.py                    # Agent tools and the category list
│   ├── fallback.py                 # Backup AI -> offline rules -> save and flag
│   ├── backup_llm.py  offline_rules.py
│   ├── item_question.py            # Chat asks "what was this for?" for a store and an amount only
│   ├── categoriser.py  receipt_scanner.py  charts.py
│   ├── db.py  trip_db.py  recurring.py  paths.py   # SQLite layers, schedule, locations
│   ├── csv_io.py  dates.py         # CSV decoding, amount and date parsing, safe export
│   ├── auth.py  shortcut.py        # Login, and the Apple Pay endpoint
│   ├── metrics.py                  # /metrics (Prometheus): model, speed, sources, backup age
│   ├── double_submit.py  config.py
├── assets/custom.css           # Teal theme and the phone layouts
├── scripts/                    # backup_db.py, deploy_server.sh, hash_password.py, make_token.py, laptop backup schedule
├── docs/                       # Guides (deploy, security, phone, Shortcut)
│   ├── archive/                # Early design docs and plans
│   ├── grafana/                # Dashboard and alert rule to import into Grafana
│   ├── images/                 # Screenshots shown in this README
│   └── linkedin/               # LinkedIn drafts and images (local only, not in git)
├── specs/                      # Plan, spec, data model, tool contracts, research, tasks
├── tests/                      # ~1,540 tests
├── Dockerfile  docker-compose.yml  Caddyfile
├── alloy/config.alloy          # Optional Grafana Alloy agent that sends /metrics to Grafana Cloud
├── .github/workflows/ci.yml    # tests on every PR, deploy after a merge to main
├── pyproject.toml  uv.lock  .env.example
```

## Tests

The suite uses temporary databases, so it never touches your real `expenses.db` or `trips.db`.

```bash
uv run pytest tests/ -v
```

About 1,540 tests cover the database layers, agent tools, fallback chain, CSV import and export, login, the Shortcut endpoint, metrics and the Grafana files, deploy settings and the phone layouts (CSS rules are parsed and the search toggle runs under Node when it is installed). Changes go in as small pull requests, tests first.
