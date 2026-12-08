# Bull Online Assessment

A Python (Flask + Gunicorn) application that hosts the Bull Machines online assessment on your own server and domain. It has two backend modes:

- **`BACKEND=local` (default):** standalone. This server holds candidates, questions, results and the audit log in a SQLite database and mails OTPs over SMTP. n8n is not needed.
- **`BACKEND=n8n`:** the original gateway mode. Every API call is forwarded to the n8n workflow "Bull Online Assessment - Portal and API" (id `25izjpOLsDxgE4gB`).

```
Candidate / Admin browser
        |  https://assessment.yourdomain/bull-assessment
        v
   nginx (TLS)  -->  gunicorn :8000  -->  SQLite  data/assessment.db
                                     -->  SMTP server (OTP and confirmation mail)
```

## Routes

| Path | Purpose |
|---|---|
| `GET  /bull-assessment` | Candidate test page (email OTP, timer, autosave, proctoring) |
| `GET  /bull-assessment-admin` | Admin console (results, grading, shortlist, Excel question upload, settings, admins, audit log) |
| `POST /bull-assessment-api` | JSON API used by both pages |
| `GET  /healthz` | Liveness check. `/healthz?deep=1` also checks the database and reports whether mail is configured |

All three routes must stay under the same prefix (`URL_PREFIX`), because the pages call the API by a relative path.

API actions:
- Candidate: `config`, `request_otp`, `verify_otp`, `save`, `submit`
- Admin: `admin_request_otp`, `admin_verify_otp`, `admin_data`, `admin_grade`, `admin_set_shortlist`, `admin_reset_candidate`, `admin_toggle_question`, `admin_upload_questions`, `admin_save_settings`, `admin_add_admin`, `admin_remove_admin`

## Candidate journey (local backend)

Sign in with email OTP, then a menu with two rounds:

| Menu item | What happens |
|---|---|
| **Round 1** | Aptitude, then Mindset Quiz, then GK Quiz, one after another. Each test has its own timer and starts when the candidate presses Start. After the GK Quiz: "Thank you for attending". |
| **Technical Round** | The candidate picks Mechanical, Electrical or Electronics and gets that branch's questions only. The branch cannot be changed once started. |

Each round can be attended once per email ID, in either order. The pages fit desktop and phone screens.

Each test draws its questions from the question-bank **section** of the same name. Section names must match exactly: `Aptitude`, `Mindset`, `General Knowledge`, `Technical - Mechanical`, `Technical - Electrical`, `Technical - Electronics`.

- The HR question bank (Mechanical 25, Electrical 50, Electronics 25, Mindset 20, GK 25) is loaded into an empty database (`SEED_QUESTION_BANK=true`). Source: `app/question_bank.py`.
- **Aptitude has no HR paper yet.** `SEED_SAMPLE_QUESTIONS=true` loads 5 placeholder questions (`updated_by = sample`). Replace them by uploading the real paper with section `Aptitude`, then set `SEED_SAMPLE_QUESTIONS=false`.
- **Mindset Quiz** uses question type `scale`: `answer` holds the points for each option in order (for example `3,2,1,0`). Maximum 60. Bands: 45-60 Strong Growth, 34-44 Growth with some Fixed ideas, 21-33 Fixed with some Growth ideas, 0-20 Strong Fixed. It has no pass mark and is left out of the candidate's overall score and percentage.
- Duration and number of questions per test are set in the admin console, Test settings (0 questions = every active question of the section). The timings in `STAGE_DEFAULTS` (`app/backend.py`) are placeholders until HR confirms them.
- Questions whose options refer to other options ("All of the above", "Both A and C") are loaded with option shuffling off.

## Assessment rules (local backend)

These rules are implemented in `app/backend.py`. **HR must confirm them before go-live.**

| Item | Rule |
|---|---|
| Question paper | `q_count` questions drawn at random from all active questions; options shuffled where `shuffle_options = Y` |
| single / multi | Full marks only when the selection exactly matches the key. No partial marks for multi |
| numeric | Correct when the answer is within the tolerance (`154\|0.5`) |
| short | 0 until an admin grades it in the scorecard. The result shows "Pending grading" until then |
| Negative marks | `negative` marks deducted for each wrong single, multi or numeric answer |
| Result | Pass when % >= `cutoff_pct` |
| Re-entry | Allowed within `resume_window_min` of the start and up to `max_resumes` times. A new login closes the older window |
| Auto-submit | At time-up, at the window-leave limit (`max_violations`), or 2 minutes after the deadline if the browser was closed |
| OTP | 6 digits, valid for 10 minutes, single use, 5 wrong tries then a new OTP is needed, 30 s between requests |
| Admin session | 12 hours |
| Test open/closed | A new database starts **closed**. An admin opens it in Settings ("Accepting candidates") |

## Deploy option A: Linux server with systemd and nginx

Requires Python 3.9 or later, nginx with a TLS certificate, and outbound SMTP access (port 587 or 465) to your mail server.

```bash
sudo useradd -r -m -d /opt/bull-assessment-gateway bullapp
sudo unzip bull-assessment-gateway.zip -d /opt/
cd /opt/bull-assessment-gateway
sudo mkdir -p data
sudo chown -R bullapp:bullapp /opt/bull-assessment-gateway

sudo -u bullapp python3 -m venv .venv
sudo -u bullapp .venv/bin/pip install -r requirements.txt
sudo -u bullapp cp .env.example .env
sudo -u bullapp chmod 600 .env
sudo -u bullapp nano .env       # set ADMIN_EMAILS and SMTP_*; keep DEV_FIXED_OTP blank

# optional checks
sudo -u bullapp .venv/bin/pip install pytest && sudo -u bullapp .venv/bin/python -m pytest -q
sudo -u bullapp .venv/bin/gunicorn -c gunicorn.conf.py wsgi:app     # Ctrl+C after it starts

sudo cp deploy/bull-assessment.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now bull-assessment
sudo systemctl status bull-assessment
curl "http://127.0.0.1:8000/healthz?deep=1"     # expect "db":"ok","mail_configured":true

sudo cp deploy/nginx-bull-assessment.conf /etc/nginx/sites-available/bull-assessment
# edit server_name and certificate paths, then:
sudo ln -s /etc/nginx/sites-available/bull-assessment /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

Daily backup (cron for user `bullapp`):

```
15 1 * * *  cd /opt/bull-assessment-gateway && .venv/bin/python scripts/backup_db.py
```

Backups go to `data/backups/`, and the newest 30 are kept. Copy them off the server as well.

## Deploy option B: Docker

```bash
cp .env.example .env            # edit; chmod 600 .env
mkdir -p data && sudo chown 10001:10001 data     # container user must be able to write here
docker compose up -d --build
curl "http://127.0.0.1:8000/healthz?deep=1"
```

The database is in `./data` on the host and survives rebuilds. Put the same nginx site in front.

## First use after deployment

1. Open `https://<your-host>/bull-assessment-admin` and log in with an email from `ADMIN_EMAILS`. The OTP arrives by mail.
2. **Settings tab:** set the test name, duration, questions per candidate, marks, negative marks, cut-off, warning minute, window-leave limit and re-entry rules. Tick **Accepting candidates** and save.
3. **Question bank tab:** download the template, fill it in (the `section` column is Aptitude, Technical and so on), and upload it.
4. **Admins tab:** add the other HR admins.
5. Test once end to end with your own email, then use **Allow re-attempt** on that test candidate.
6. Share the candidate link `https://<your-host>/bull-assessment`.

### Moving from n8n

The local backend starts empty. Candidates and results already held in n8n are **not** copied.
1. Before switching, use the live admin console to export the results (Excel) and the question bank (Export).
2. If the pages were changed in n8n, run `python scripts/refresh_pages.py` with `BACKEND=n8n` while n8n is reachable, to update `app/pages/`.
3. Upload the exported question bank to the new server. Figures that the export shows as `[embedded]` or `[image]` are **not** carried over; give them an `https://` image link or re-attach them.
4. Copy the Settings values from the live console.

## Local testing on Windows (no server, no mail)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt pytest
copy .env.example .env
# in .env: TRUSTED_PROXY_COUNT=0, ADMIN_EMAILS=admin@bull.local, SEED_SAMPLE_QUESTIONS=true, DEV_FIXED_OTP=123456
.venv\Scripts\python -m pytest -q
.venv\Scripts\python wsgi.py        # gunicorn does not run on Windows
```

Open http://127.0.0.1:8000/bull-assessment-admin, log in as `admin@bull.local` with OTP `123456`, and switch on **Accepting candidates**. Delete the `data` folder to start again. With `SMTP_*` filled in, real mail is sent.

## Configuration (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `BACKEND` | `local` | `n8n` forwards to the n8n workflow |
| `DATA_DIR` | `./data` | Database and backups |
| `ADMIN_EMAILS` | blank | First admins, created at first start |
| `SMTP_HOST` / `PORT` / `SSL` / `STARTTLS` / `USER` / `PASSWORD` / `FROM` / `FROM_NAME` | | Mail server. Without it, OTP requests return "Mail is not configured" |
| `SEND_CONFIRMATION_MAIL` | `true` | Mail the candidate after submission (no score is included) |
| `SEED_SAMPLE_QUESTIONS` | `false` | 8 sample questions in an empty bank, for testing |
| `DEV_FIXED_OTP` | blank | Development only. **Must stay blank on the server** |
| `URL_PREFIX` | blank | For example `/assessment` |
| `ADMIN_ALLOWED_IPS` | blank (all) | For example the office LAN and VPN range |
| `TRUSTED_PROXY_COUNT` | `1` | Use `0` if nothing sits in front of gunicorn |
| `MAX_BODY_MB` | `25` | Keep nginx `client_max_body_size` the same |
| `N8N_*`, `PAGE_SOURCE` | | Used only with `BACKEND=n8n` |

## Hardening and data protection

1. Set `ADMIN_ALLOWED_IPS` to the office and VPN ranges.
2. Keep `.env` at `chmod 600`. Use a dedicated sender mailbox, not a personal one.
3. Candidate email, mobile, IP, answers and proctoring events are personal data under DPDPA. The database and backups need access control, encryption at rest where possible, and a retention period agreed with HR and Legal.
4. The admin page loads its Excel and PDF libraries from cdnjs.cloudflare.com, so admin browsers need internet access.

## Troubleshooting

- **"Mail is not configured on the server":** `SMTP_HOST` or `SMTP_FROM`/`SMTP_USER` is blank.
- **"Could not send the mail":** look in `journalctl -u bull-assessment` (or `docker logs`) for the SMTP error. Common causes: wrong password, SMTP AUTH disabled on the Office 365 mailbox, Gmail needing an App Password, or the firewall blocking port 587/465.
- **OTP mail lands in spam:** ask IT to add the sending server to the domain SPF record, or send through the company's own mail server.
- **`database is locked` in the logs:** the `data` folder is on a network share. Keep it on a local disk.
- **All candidates show the same IP:** nginx is not sending `X-Forwarded-For`, or `TRUSTED_PROXY_COUNT` is wrong.
