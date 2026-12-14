# Deploying ExpenseAI online (Oracle Always Free VM)

Goal: reach the app from anywhere over HTTPS, behind the login, with the data on a disk that survives restarts and a nightly backup that leaves the server.

Steps 1 and 2 are specific to Oracle Cloud. **Steps 3 to 10 work on any Linux server with Docker**, so if Oracle sign-up stays blocked you can use another VM and skip 1 and 2.

> Not verified by me: Oracle's console wording, which free shapes are available in your region, and the DuckDNS web pages change over time. Where a step says "look for", use the closest label you see.

## What runs where

```
Internet --443--> Caddy (HTTPS, certificate renewed automatically) --> app (gunicorn, one worker)
                                                                         |
                                                              ./data on the server
                                                  expenses.db, trips.db, backups/, config/
```

Only ports 80 and 443 are published. The app port (8050) is never reachable from outside. The login guards every page and callback; `/healthz`, `/login` and `/logout` are the only open paths.

## 1. Create the Oracle VM

1. Sign up for Oracle Cloud "Always Free" (card needed for identity verification). Pick a home region; it cannot be changed later.
2. Create a compute instance: image **Ubuntu 24.04** (22.04 also fine; not 20.04, which is out of standard support), shape from the Always Free list:
   - **Ampere `VM.Standard.A1.Flex`** (ARM, up to 4 OCPU / 24 GB free): the better server, e.g. 2 OCPU / 12 GB. The Docker image is multi-arch.
   - **AMD `VM.Standard.E2.1.Micro`** (x86, 1 GB RAM): works for one user **with the swap file in section 3**. Under "Change shape" it is listed in "Specialty and previous generation".
   - "Out of capacity" errors are common for A1 (they name the availability domain). Try another availability domain, a smaller size, a later time of day, or the Micro. Do not click "Upgrade" to make it work unless you want a pay-as-you-go account.
   - Leave Shielded instance and Confidential computing off; keep the default boot volume (~47 GB).
3. SSH: use a key just for this server. `ssh-keygen -t ed25519 -f ~/.ssh/oracle_expenseai -C expenseai-oracle`, then paste the content of `~/.ssh/oracle_expenseai.pub` under "paste public keys". Never paste the file without `.pub`. Log in with `ssh -i ~/.ssh/oracle_expenseai ubuntu@<public-ip>`.
4. Networking: on a new account there is no network yet, so choose "Create new virtual cloud network" and "Create new public subnet", and switch on "Automatically assign public IPv4 address". If the instance ends up without a public IP: instance, Attached VNICs, primary VNIC, IP administration, edit the private IP, "Ephemeral public IP".
5. Note the instance's **public IP**.
6. Network: in the instance's subnet **security list** (or network security group) add ingress rules for TCP **80** and **443** from `0.0.0.0/0`. Keep SSH (22) as it is; restricting it to your own IP is better if your IP is stable.

## 2. Free HTTPS name

Caddy needs a domain name to get a certificate. A free one:

1. Sign in at duckdns.org and create a subdomain, e.g. `myexpenses` (gives `myexpenses.duckdns.org`). Set its IP to the VM's public IP.
2. Keep the DuckDNS **token** private; it is not needed again unless the IP changes. (An Oracle public IP stays the same while the instance exists; reserve it if you want certainty.)

## 3. Prepare the server

First check the server size, and add a swap file if it has about 1 GB of RAM (the Micro shape). It is a safety net so builds and the app are not killed when memory runs short:

```bash
free -h
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Check that SSH only accepts your key (Ubuntu cloud images do this by default):

```bash
sudo sshd -T | grep -Ei 'passwordauthentication|permitrootlogin|pubkeyauthentication'
# want: passwordauthentication no, pubkeyauthentication yes
```

Port 22 must be open to reach the server; limiting it to your own IP in the security list (`<your-ip>/32`) removes almost all bot traffic, but you must update the rule when your IP changes. Never restrict ports 80 and 443.

```bash
ssh ubuntu@<public-ip>
sudo apt-get update && sudo apt-get -y upgrade
curl -fsSL https://get.docker.com | sudo sh        # Docker + compose plugin
sudo usermod -aG docker $USER && exit              # log in again so the group applies
```

Open the VM's own firewall. Oracle's Ubuntu images block everything except SSH with `iptables`, even when the security list is open (a commonly needed step; if `curl` from outside still times out, this is why):

```bash
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80  -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo apt-get -y install iptables-persistent && sudo netfilter-persistent save
```

Note: Docker publishes ports by editing iptables itself, so `ufw` rules do not restrict published ports. That is fine here because only 80 and 443 are published.

## 4. Get the code and configure it

```bash
git clone https://github.com/KavishBhatia/expenseai.git AI_agent_expense_tracker
cd AI_agent_expense_tracker
mkdir -p data/config && sudo chown -R 1000:1000 data     # the container runs as uid 1000
```

The GitHub repository is called `expenseai`. The clone command puts it in a folder named `AI_agent_expense_tracker` on purpose: the rest of this guide, the cron job and the deploy script use that server folder name. A server that was cloned before the rename keeps working (GitHub redirects the old address); the folder name does not have to change.

`data/` now belongs to uid 1000, not to your login user (`ubuntu`), so **later commands that write into it need `sudo`** (copying databases or credentials in, for example). Reading works without it.

Create the login values **on your laptop** (so the password never touches the server in plain text):

```bash
uv run python scripts/hash_password.py
```

Then create `.env` on the server (`nano .env`, then `chmod 600 .env`). Keep the single quotes around the hash and the secret, because `$` signs mean something to Docker otherwise:

```
DOMAIN=myexpenses.duckdns.org
APP_ENV=production
APP_USERNAME=your-username
APP_PASSWORD_HASH='scrypt:...'
SECRET_KEY='...64 hex characters...'
GOOGLE_API_KEY=...
GROQ_API_KEY=...
```

`docker-compose.yml` forces `APP_ENV=production` itself, and the app refuses to start in production without the three login values. `.env` is never committed and never copied into the image.

## 5. Move your existing data (optional but usual)

**One rule afterwards: the server is the only place you add expenses.** Two copies of the database drift apart and nothing merges them back. Keep the laptop files as a backup, but stop using the laptop app for new entries.

First complete section 6 to build and start the containers and verify the login, then return here. That first start creates empty databases in `data/`; the steps below replace them.

1. On the laptop, make consistent copies (safe while the local app runs) and note the row count:
   ```bash
   cd ~/hobby/AI_agent_expense_tracker
   sqlite3 expenses.db ".backup /tmp/expenses_export.db"
   sqlite3 trips.db    ".backup /tmp/trips_export.db"
   sqlite3 /tmp/expenses_export.db "select count(*) from expenses where deleted=0"
   ```
2. Upload to the server's `/tmp`:
   ```bash
   scp -i ~/.ssh/oracle_expenseai /tmp/expenses_export.db /tmp/trips_export.db ubuntu@<public-ip>:/tmp/
   ```
3. On the server, stop the app, keep a copy of what is there, swap the files in and start again:
   ```bash
   cd ~/AI_agent_expense_tracker
   docker compose stop app
   sudo mkdir -p data/pre-import && sudo cp data/*.db data/pre-import/
   sudo cp /tmp/expenses_export.db data/expenses.db
   sudo cp /tmp/trips_export.db    data/trips.db
   sudo chown 1000:1000 data/*.db
   docker compose start app
   ```
4. Compare the count on the server with the one from step 1:
   ```bash
   docker compose exec -T app uv run --no-sync python -c "import sqlite3; print(sqlite3.connect('/data/expenses.db').execute('select count(*) from expenses where deleted=0').fetchone()[0])"
   ```
5. Click through History, Dashboard, Budgets, Trips and Recurring in the browser, add and delete a test expense, then `docker compose restart app` and check it is all still there.
6. Delete the exports, which hold your financial data: `rm /tmp/expenses_export.db /tmp/trips_export.db` on both machines.

## 6. Start

```bash
docker compose up -d --build
docker compose logs -f app        # Ctrl+C when you see gunicorn listening
```

Check from your phone on mobile data:

1. `https://myexpenses.duckdns.org/healthz` shows `{"status":"ok"}`.
2. `https://myexpenses.duckdns.org/` redirects to the login page, the certificate is valid.
3. Log in, add an expense, then `docker compose restart app` and confirm it is still there.

Certificates: Caddy asks Let's Encrypt on the first request; allow a minute. If it fails, `docker compose logs caddy` says why (usually port 80 or 443 not reachable, or the DNS name not pointing at the VM yet).

## 7. Nightly backups

Each run of the script makes a consistent copy of both databases in `data/backups/` on the server (30 days kept) **and**, when the Google credentials are present, uploads the same files to the Google Drive folder `ExpenseTrackerBackups`. The local copy is for quick restores; the Drive copy survives losing the server. `--local` skips the upload.

Run once by hand:

```bash
docker compose exec -T app uv run --no-sync python scripts/backup_db.py --local
ls data/backups
```

**Switch off the laptop's backup schedule first** (`bash scripts/uninstall_backup_schedule.sh` on the laptop). Laptop and server upload files with the same names (`expenses_<date>.db`) to the same Drive folder, and the later upload overwrites the earlier one, so a stale laptop database could replace the server's good backup.

**Google Drive copy:** if your laptop already uploaded backups, `~/.config/expense_tracker/` holds `credentials.json` and `gdrive_token.json` (otherwise run `uv run python scripts/backup_db.py --auth` on the laptop first). Copy them through `/tmp`, because `data/config` belongs to uid 1000:

```bash
scp -i ~/.ssh/oracle_expenseai ~/.config/expense_tracker/credentials.json ~/.config/expense_tracker/gdrive_token.json ubuntu@<public-ip>:/tmp/
# then on the server
cd ~/AI_agent_expense_tracker
sudo cp /tmp/credentials.json /tmp/gdrive_token.json data/config/
sudo chown 1000:1000 data/config/* && sudo chmod 600 data/config/*
rm /tmp/credentials.json /tmp/gdrive_token.json
docker compose exec -T app uv run --no-sync python scripts/backup_db.py
```

The full run should log `Google Drive: uploaded ...` (or `updated`); check the Drive folder. The token only covers files the app itself created in Drive (`drive.file` scope). If a later run says the token cannot be refreshed (a Google OAuth app in "Testing" mode can expire tokens after about a week), run `--auth` on the laptop again and copy the new `gdrive_token.json` over the same way.

**Schedule it with cron.** Put the command in a small script, so the cron line stays short and cannot be split by the editor (a split line gives "bad minute"):

```bash
cat > ~/expenseai_backup.sh <<'EOF'
#!/bin/sh
cd "$HOME/AI_agent_expense_tracker" && docker compose exec -T app uv run --no-sync python scripts/backup_db.py
EOF
chmod +x ~/expenseai_backup.sh
~/expenseai_backup.sh                      # run once by hand first
crontab -e                                 # add exactly this one line:
0 2 * * * $HOME/expenseai_backup.sh >> $HOME/backup-cron.log 2>&1
crontab -l                                 # confirm it is listed
```

Next morning: `tail ~/backup-cron.log` and `ls ~/AI_agent_expense_tracker/data/backups`. The app's **Backup** page shows the last local and Drive backups from the same folder and log.

**Backup alert.** After a run in which the local copies and the Google Drive uploads all worked, the script writes the time to `data/backups/last_success.txt`. The app reports it as `expenseai_last_backup_success_timestamp`, and the Grafana rule `ExpenseAIBackupMissing` (in `docs/grafana/expenseai-alerts.yaml`, see section on metrics) emails you when it is older than 26 hours. Silence means healthy. Things to know:

- A run with `--local`, a deploy's safety copy, or a run where Drive is not set up does **not** write the marker, so none of them can hide a broken Drive upload.
- Right after the first deploy with this feature there is no marker, so the alert fires after 15 minutes. Run the backup once by hand (the `docker compose exec` command above, without `--local`) and the marker appears; the alert then clears by itself.
- If the nightly run stops, the alert needs up to 26 hours plus 15 minutes to arrive. That is the price of not alerting on a slow night.

## 8. Restore from a backup

Do this once on purpose before you rely on it. Replace `<date>` below with a real date such as `2026-12-08` (typing `<date>` literally makes the commands fail and nothing is restored).

**What a restore loses:** everything added after that backup was made. The nightly backup runs at 02:00, so a backup from today holds only what existed at 02:00. The first request after a restore also re-adds recurring expenses that are due today, so those reappear by themselves.

**A. Check a backup without touching live data**

```bash
cd ~/AI_agent_expense_tracker
ls -la data/backups | tail -6
docker compose exec -T app uv run --no-sync python - <<'EOF'
import sqlite3
for name in ("expenses", "trips"):
    live = sqlite3.connect(f"/data/{name}.db")
    bak = sqlite3.connect("file:/data/backups/%s_<date>.db?mode=ro" % name, uri=True)
    print(name, "integrity:", bak.execute("pragma integrity_check").fetchone()[0])
    for (t,) in bak.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'").fetchall():
        print(f"  {t}: backup={bak.execute(f'select count(*) from {t}').fetchone()[0]} live={live.execute(f'select count(*) from {t}').fetchone()[0]}")
EOF
```

You want `integrity: ok` and backup counts equal to or a little below the live counts.

**B. Restore** (the current files are kept in `data/pre-restore/` first)

```bash
cd ~/AI_agent_expense_tracker
docker compose stop app
sudo mkdir -p data/pre-restore && sudo cp data/*.db data/pre-restore/
sudo cp data/backups/expenses_<date>.db data/expenses.db
sudo cp data/backups/trips_<date>.db    data/trips.db
sudo chown 1000:1000 data/*.db
docker compose start app
```

`sudo` is needed because `data/` belongs to uid 1000. Then log in and check History, Dashboard and Trips. To undo, stop the app, copy `data/pre-restore/*.db` back the same way, chown, start. To confirm a restore really changed something: `sudo cmp data/expenses.db data/pre-restore/expenses.db` reports a difference when it did.

**C. From Google Drive** (when the server is gone, or to check the off-server copy): download the files from the `ExpenseTrackerBackups` folder, `scp` them into `/tmp` on the server, `sudo cp` them into `data/backups/`, and continue with B.

## 9. Updates and rollback

```bash
cd ~/AI_agent_expense_tracker
git pull
docker compose up -d --build
```

Roll back with `git checkout <previous-commit>` and the same `docker compose up -d --build`. The data in `./data` is untouched by rebuilds.

### Automatic deploys (GitHub Actions)

`.github/workflows/ci.yml` runs the tests on every pull request. After a merge to `main` it runs them again and, if they pass, deploys that exact commit to the server over SSH. The server side is `scripts/deploy_server.sh`, installed once as `/usr/local/bin/expenseai-deploy`. It accepts only `deploy <40-character commit sha>`, checks the commit is on `origin/main`, fast-forwards the checkout, makes a safety copy of the databases, runs `docker compose up -d --build`, and waits for `/healthz` (two successful checks a few seconds apart). If the build fails or the new version does not stay healthy, it goes back to the previous commit, rebuilds it, checks it again, and the GitHub run turns red (a final "ROLLBACK FAILED" line in the log means the site may be down and needs a look). It refuses a commit older than the one already running, runs one deploy at a time, and keeps going if the SSH connection drops. The data in `./data` is never touched.

The deploy key can do **only** that one job (forced command plus `restrict`: no shell, no port forwarding), and it only exists in a GitHub Environment limited to `main`. Pull requests from forks never get the secrets. Port 22 must be reachable from GitHub (open to all, key-only login): if you narrow it to your own IP in the security list, deploys stop working.

**One-time setup** (nothing secret goes into chat or into the repo):

1. **New deploy-only key on your laptop**, in a scratch folder (not `~/.ssh`; your `oracle_expenseai` key stays untouched):
   ```bash
   mkdir ~/deploykey-tmp && cd ~/deploykey-tmp
   ssh-keygen -t ed25519 -f deploy_key -N "" -C expenseai-github-deploy
   ssh-keyscan -t ed25519 <public-ip> > known_hosts
   ssh-keygen -lf known_hosts
   ```
   Check that the fingerprint printed by the last command equals the one on the server: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` (run it over your normal SSH login). That is what protects the deploy from a man in the middle.
2. **On the server**, install the script and allow the key to run only it:
   ```bash
   cd ~/AI_agent_expense_tracker && git pull
   sudo install -m 755 -o root -g root scripts/deploy_server.sh /usr/local/bin/expenseai-deploy
   echo 'command="/usr/local/bin/expenseai-deploy",restrict <paste the single line from deploy_key.pub>' >> ~/.ssh/authorized_keys
   ```
   The login user must be allowed to run `docker compose` (it already is if you update by hand). Re-run the `sudo install` line whenever `scripts/deploy_server.sh` changes in the repo.
3. **GitHub environment and secrets** (on the laptop, in `~/deploykey-tmp`, with `gh` logged in):
   ```bash
   gh api -X PUT repos/<owner>/<repo>/environments/production \
     -F 'deployment_branch_policy[protected_branches]=false' -F 'deployment_branch_policy[custom_branch_policies]=true'
   gh api -X POST repos/<owner>/<repo>/environments/production/deployment-branch-policies -f name=main
   gh secret set DEPLOY_HOST --env production --body "<public-ip or domain>"
   gh secret set DEPLOY_USER --env production --body "ubuntu"
   gh secret set DEPLOY_SSH_KEY --env production < deploy_key
   gh secret set DEPLOY_KNOWN_HOSTS --env production < known_hosts
   rm -P deploy_key && cd ~ && rm -r ~/deploykey-tmp      # the private key now lives only in GitHub
   ```
4. **Switch it on last**: `gh variable set DEPLOY_ENABLED --body true`. Until then the `deploy` job is skipped, so nothing turns red.

**Day to day:** merge a pull request and watch the **Actions** tab; a few minutes later the server runs that commit (`git log -1` on the server shows it). **Redeploy** without a code change: Actions → CI → *Run workflow*. **Switch off:** `gh variable set DEPLOY_ENABLED --body false`. **Roll back a bad release:** revert the merge in a pull request; the pipeline deploys the revert. The script only moves forward on `origin/main`, so for an emergency by hand use the manual commands above (`git checkout <previous-commit>` on the server; then `git checkout main` again before the next automatic deploy).

### Applying hardening to a running server

A hardening update (forced login, security headers, upload limit, log rotation, Berlin time) needs no change in `.env`. On the server:

```bash
cd ~/AI_agent_expense_tracker
git pull
docker compose up -d --build
```

`up -d` recreates the `app` container (rebuild: timezone data) and the `caddy` container (new `Caddyfile`). Check it:

```bash
curl -sI https://<your-domain>          # expect strict-transport-security, x-content-type-options, x-frame-options, referrer-policy; no "server:" line
docker compose exec app date            # expect CET/CEST (Berlin time), not UTC
docker compose ps                       # both services "Up"
```

What changed: `APP_ENV=production` is now set by `docker-compose.yml` itself, so a missing line in `.env` can no longer start the app without a login (it refuses to start instead; a local `docker compose up` therefore needs the login values in `.env` too). `TZ=Europe/Berlin` makes "today" correct between 00:00 and 01:00/02:00 German time. Uploads larger than about 15 MB are refused by Caddy. Container logs are capped at 3 files of 10 MB each.

## 10. Change the password or lock everything down

- New password: run `scripts/hash_password.py` on the laptop, replace `APP_PASSWORD_HASH` in the server's `.env` (keep the single quotes), run `docker compose up -d` (no rebuild needed). All existing sessions end. A forgotten password has no reset: do the same with a new one; you only need access to the server.
- Locked out by five wrong attempts: wait 15 minutes, or `docker compose restart app` (the lockout lives in memory).
- Rotate an API key: edit `.env`, `docker compose up -d`.
- The VM is yours to keep patched: `sudo apt-get update && sudo apt-get -y upgrade` now and then, and `docker compose pull caddy && docker compose up -d` for Caddy.

## Metrics (optional)

The app serves Prometheus metrics at `GET /metrics`: replies by model (`gemini`, `groq`, `offline`), request time for chat and `/api/expense`, saved expenses per source (exact: counted from the database, so restarts and deploys do not change them), Apple Pay Shortcut requests by outcome (added, duplicate, error, wrong token, bad request, locked), blocked duplicates and the time of the newest expenses backup file.

- It is for a local scraper only. A request that came through Caddy (it carries `X-Forwarded-For`) gets 404, and the Caddyfile also answers 404 for `/metrics`. Check from outside: `curl -i https://<your-domain>/metrics` must say 404.
- Optional extra lock: set `METRICS_TOKEN` (at least 32 characters, made with `scripts/make_token.py`) in the server's `.env`. The scraper then must send it as a `Bearer` token, otherwise `/metrics` answers 401. Paste it on the server only, never in chat.
- From the VM, `docker compose exec -T app python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8050/metrics').read().decode())"` shows the numbers.

### Send the metrics to Grafana Cloud (optional)

A small Grafana Alloy container scrapes `/metrics` every minute and sends it to Grafana Cloud (free tier: 10,000 series; the app uses a few dozen). It is off unless you switch it on, it gets only its own variables, and it is capped at 192 MB of memory because the server has 1 GB.

1. Create a free Grafana Cloud account. In **Connections**, choose **Hosted Prometheus metrics**, then **Via Grafana Alloy**.
2. Create an access token (scope `set:alloy-data-write`, expiry 1 year). It is shown once. Note the **URL** (ends in `/api/prom/push`) and the **username** (a number).
3. On the **server**, add these lines to `.env` with the server's editor. Never paste the token into chat, a screenshot or the repository:

   ```
   COMPOSE_PROFILES=metrics
   GRAFANA_CLOUD_URL=https://<your-stack>.grafana.net/api/prom/push
   GRAFANA_CLOUD_USER=<numeric user id>
   GRAFANA_CLOUD_TOKEN=<the access token>
   ```

   Optional extra lock: `METRICS_TOKEN` (at least 32 characters, from `scripts/make_token.py`, no spaces or quotes around it). The app then answers 401 on `/metrics` without it, and Alloy sends it for you.
4. Start it: `docker compose up -d` (a normal deploy does this too). Check: `docker compose ps` shows `alloy` running, `docker compose logs alloy --tail 20` shows no errors, and after a few minutes the metric `expenseai_chat_replies_total` appears in Grafana under **Explore**.
5. Switch it off: run `docker compose --profile metrics stop alloy`, then remove `COMPOSE_PROFILES=metrics` from `.env`. Removing the line alone does **not** stop a running Alloy: it keeps sending, with the token still in its environment. The app is not affected either way. If you revoke the token in Grafana, stop Alloy first.

Dashboard: in Grafana choose **Dashboards → New → Import**, upload `docs/grafana/expenseai-dashboard.json`, pick your Prometheus data source (the one ending in `-prom`) and import. It shows whether the scrape is up, the backup age, which model answered, request times and where expenses come from. Importing it again later replaces it (the file has a fixed id).

Alert by email: in Grafana choose **Alerts & IRM → Alerting → Alert rules → More → Import alert rules**, upload `docs/grafana/expenseai-alerts.yaml`, pick the same Prometheus data source and a folder (for example `ExpenseAI`). The rule can arrive **paused**: open it, use **Resume**, and after a minute or two check that it shows **Normal** (green). The rule `ExpenseAIScrapeDown` fires when the metrics are down or missing for 10 minutes, which covers both the app and Alloy stopping. The second rule, `ExpenseAIBackupMissing`, fires when no nightly backup has fully succeeded for 26 hours (see section 7, "Backup alert"). Both send their message to the **contact point** of your notification policy (Alerts & IRM → Contact points). Grafana Cloud's default one emails the account address; check it there and use **Test** to see the email arrive. If the import option is missing, create the rule by hand with the expression and the 10 minute "for" from the file.

Renew the token before it expires (Grafana Cloud, Access Policies), then change `GRAFANA_CLOUD_TOKEN` and run `docker compose up -d`.

## What the `.env` values are

| Value | Meaning |
|---|---|
| `DOMAIN` | Your DuckDNS name; Caddy gets the HTTPS certificate for it |
| `APP_ENV=production` | Makes the cookie Secure, trusts Caddy's forwarded address and refuses to start without a login. Do not set it on the laptop (the Secure cookie would break login over plain `http://localhost`) |
| `APP_USERNAME`, `APP_PASSWORD_HASH` | The login. The hash is made by `scripts/hash_password.py` and may be reused from the laptop; keep it in single quotes |
| `SECRET_KEY` | Random string that signs the login cookie, at least 32 characters (`python3 -c "import secrets; print(secrets.token_hex(32))"`). Not the password and not used to encrypt data. Changing it logs everyone out once. Use a different value than the laptop |
| `GOOGLE_API_KEY`, `GROQ_API_KEY` | The AI providers (Groq only as backup) |

Write plain values: no `<` `>` or placeholder text. See also [security-and-operations.md](security-and-operations.md) and [phone-usage.md](phone-usage.md).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Browser cannot connect on 443 | Security list rule missing, or the VM `iptables` step in section 3 skipped |
| Certificate error | DNS name not pointing at the VM yet, port 80 blocked; see `docker compose logs caddy` |
| App container restarts in a loop | `docker compose logs app`: usually a missing login value (production fails closed) or `data/` owned by root (`sudo chown -R 1000:1000 data`) |
| Logged out after every restart | `SECRET_KEY` missing or changing; it must be set in `.env` |
| Chat says Gemini unavailable | Check `GOOGLE_API_KEY`; the Groq backup and the offline rules still save the expense |
| Backup finds no Drive token | Copy the token and credentials as in section 7 |
| `Permission denied` writing into `data/` | It belongs to uid 1000; use `sudo` for the copy, then `sudo chown 1000:1000` the files |
| `bad minute` when saving the crontab | The line was split or extra text was pasted; use the script and single line from section 7 |
