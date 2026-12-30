# Lucky Draw History

Phone lookup for Reno Fiesta and IDLah lucky draw wins. Staff enter a homeowner or designer number and see only that number’s rows. Admins sign in and see the full list.

Winner history is built in memory from three sources:

- `data/pre_renocode.csv.enc.b64.txt` — winners from before Renocode
- Supabase REST (`events`, `attendees`, `attendees_rf23_draft_backup`, `audit_log`), read with GET only
- Sure-Win Spin Google Sheet (`Entries`, plus `Events` for labels), read with GET only when the Google env vars below are set. Missing credentials skip this source. Voided, spam, incomplete, test-event, and `8000xxxx` rows are left out. A spin already listed in Renocode for the same event, homeowner number, and designer number is kept once.

Designers sign in at `/id/login` with the email and phone saved on the spin sheet. A 6-digit code is emailed only when those details match, and the page always shows the same “code is on its way” message. After sign-in, `/id` lists that designer’s wins. Claim pages at `/claim/{token}` need that designer session; the email link is only a deep link. Admins sign in with an emailed code. `ADMIN_OWNER_EMAILS` seeds the owner. `ADMIN_PASSWORD` remains a break-glass owner login unless `ADMIN_PASSWORD_LOGIN` is off. Submissions are written to a `Claims` tab, admin accounts live on an `Admins` tab, and proof files stay off the public site. The declaration and terms live in `app/claim_terms.json` and need Fu Jia’s approval before go-live.

A Designer Name column shows the designer recorded with each win (pre-Renocode `designer`, Renocode `lucky_draw[].designer` backfilled from the audit log, or the spin sheet `designer_name`); it shows — when none was recorded. A Value column is filled only when the prize name itself states an amount (for example `$40 Grab voucher` or `IKEA100`). Names with no amount, such as `Grab Voucher` or a Dyson, stay blank. The service pulls every configured source when it starts and again at 8pm SGT on event days and the day after. A failed pull keeps the last good list. Each encrypted file is base64 of a 12-byte IV plus AES-256-GCM ciphertext and tag (no extra data). `DATA_KEY` is the base64 form of the 32-byte key.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export ADMIN_PASSWORD="choose-a-password"
export SESSION_SECRET="choose-a-long-random-string"
export DATA_KEY="base64-32-byte-key"
export SUPABASE_URL="https://your-project.supabase.co"
export SUPABASE_SERVICE_ROLE_KEY="service-role-key"
# Optional. Same names as the spin site. Share the sheet with the service
# account as Viewer for history reads. Claim writes need Editor, and the
# service account must be allowed to add the Claims tab.
# export GOOGLE_SHEETS_ID="spreadsheet-id"
# export GOOGLE_SERVICE_ACCOUNT_EMAIL="reader@….iam.gserviceaccount.com"
# export GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"
# Claim links stay closed until CLAIM_LINK_SECRET matches the spin site.
# export CLAIM_LINK_SECRET="same-secret-as-the-spin-site"
# export CLAIM_BASE_URL="https://history.renofiesta.sg"
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-43123}"
```

The app still starts if those variables are missing. Admin sign-in stays closed without `ADMIN_PASSWORD`. Optional `VIEWER_PASSWORD` lets lookup staff sign in without admin pages. Designer phone maps stay empty until `data/designer_constants.json.enc.b64.txt` can be decrypted. Health check: `GET /healthz`.

The encrypted history files are not in this repository yet. Add them before you expect past winners:

- `data/pre_renocode.csv.enc.b64.txt`
- `data/designer_constants.json.enc.b64.txt`

With Supabase credentials set, live Renocode rows still load. Without those credentials and without the files, a lookup reports that the number has no records.

## Encrypt a file

`DATA_KEY` is read from the environment, not from the command arguments.

```bash
DATA_KEY="base64-32-byte-key" python tools/encrypt_file.py plain.csv data/pre_renocode.csv.enc.b64.txt
```

Designer constants use the same format. The JSON object has `VERIFIED_TYPO_CANONICAL` and `WHATSAPP_KNOWN_NUMBERS` (keys are `Firm|designer name`). Until that file is added, the maps are empty.

## Tests

```bash
pytest
```

## Render

`render.yaml` defines a free web service in Singapore. In the Render dashboard, set:

| Variable | Purpose |
| --- | --- |
| `ADMIN_PASSWORD` | Break-glass owner password. Ignored when `ADMIN_PASSWORD_LOGIN` is off |
| `ADMIN_PASSWORD_LOGIN` | Set to `0` to disable the break-glass password |
| `ADMIN_OWNER_EMAILS` | Comma-separated owner emails seeded onto the Admins tab. Default none until set |
| `VIEWER_PASSWORD` | Optional lookup-only sign-in |
| `SESSION_SECRET` | Signs the session and lookup cookies |
| `DATA_KEY` | Decrypts the CSV and constants files |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Read-only use inside the app (GET only) |
| `GOOGLE_SHEETS_ID` | Optional. Spin-site spreadsheet id. Unset skips Sure-Win Spin rows |
| `GOOGLE_SERVICE_ACCOUNT_EMAIL` | Optional. Service account that can read that sheet |
| `GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY` | Optional. Service-account private key; newlines may be written as `\n` |
| `CLAIM_LINK_SECRET` | Shared with the spin site. Unset keeps every claim route on a “not available yet” page |
| `CLAIM_BASE_URL` | Public history origin used in admin notification links. Default `https://history.renofiesta.sg` |
| `CLAIM_NOTIFY_TO` | Comma-separated claim alert recipients. Default `eden@idlah.sg,fujia@idlah.sg` |
| `SMTP_HOST` | Mail host. Default `smtp.gmail.com` |
| `SMTP_PORT` | Mail port. Default `465` |
| `SMTP_USER` | SMTP username. Unset skips outbound claim email and logs that without personal data |
| `SMTP_PASS` | SMTP password |
| `EMAIL_FROM` | From address for claim email |
| `R2_ACCOUNT_ID` | Cloudflare R2 account for durable proof files |
| `R2_ACCESS_KEY_ID` | R2 access key |
| `R2_SECRET_ACCESS_KEY` | R2 secret key |
| `R2_BUCKET` | R2 bucket. If any R2 variable is missing, proofs use local disk and a warning is logged because that disk is not durable |
| `PRE_RENOCODE_CSV_ENC` | Optional encrypted CSV payload; file is used when unset |
| `DESIGNER_CONSTANTS_ENC` | Optional encrypted constants payload; file is used when unset |
| `TRUST_CF_CONNECTING_IP` | Leave unset until Cloudflare is the only path to the origin |

See `docs/SECURITY_REMEDIATION.md` for the remaining manual steps.

Build command: `pip install -r requirements.txt`

Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --no-access-log`

Access logs stay on the app logger, which records the path without claim tokens.

Free instances sleep after a quiet period. The list is rebuilt on the next boot.
