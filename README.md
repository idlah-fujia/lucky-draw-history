# Lucky Draw History

Phone lookup for Reno Fiesta and IDLah lucky draw wins. Staff enter a homeowner or designer number and see only that number’s rows. Admins sign in and see the full list.

Winner history is built in memory from three sources:

- `data/pre_renocode.csv.enc.b64.txt` — winners from before Renocode
- Supabase REST (`events`, `attendees`, `attendees_rf23_draft_backup`, `audit_log`), read with GET only
- Sure-Win Spin Google Sheet (`Entries`, plus `Events` for labels), read with GET only when the Google env vars below are set. Missing credentials skip this source. Voided, spam, incomplete, test-event, and `8000xxxx` rows are left out. A spin already listed in Renocode for the same event, homeowner number, and designer number is kept once.

The site root `/` sends visitors to designer sign-in at `/login`. Designers sign in there with the email and phone saved on the spin sheet. A 6-digit code is emailed only when those details match, and the page always shows the same “code is on its way” message. The code form is `/login/code`. After sign-in, `/id` lists every win for that designer phone, including pre-Renocode, Renocode, and spin wins. Unclaimed wins show **Click here to claim**, which opens the existing claim form. Claim pages at `/claim/{token}` need that designer session; the email link is only a deep link. Admins sign in at `/login/admin` with an email and password. Visiting `/admin` (or any other admin page) sends a signed-out visitor to `/login/admin`. `ADMIN_OWNER_EMAILS` seeds owner accounts. Owners with no password yet use **Forgot password** on `/login/admin` to receive a set-password link. Old designer URLs `/id/login` and `/id/login/code` redirect to `/login` and `/login/code`. The shared break-glass password login has been removed. Submissions are written to a `Claims` tab, admin accounts live on an `Admins` tab, activity is written to an `Activity` tab, and proof files stay off the public site. The declaration and terms live in `app/claim_terms.json` and need Fu Jia’s approval before go-live.

Admin and designer sign-in last at most 24 hours from login, and end after 60 minutes with no authenticated request. Each signed-in request refreshes last activity. Open pages also sign the browser out after 60 minutes without clicks, typing, or scrolling. Optional `SESSION_MAX_AGE_HOURS` and `SESSION_IDLE_MINUTES` override those defaults; they are not required on Render. Sessions issued before this change have no activity timestamps and must sign in again.

A Designer Name column shows the designer recorded with each win (pre-Renocode `designer`, Renocode `lucky_draw[].designer` backfilled from the audit log, or the spin sheet `designer_name`); it shows — when none was recorded. A Value column is filled only when the prize name itself states an amount (for example `$40 Grab voucher` or `IKEA100`). Names with no amount, such as `Grab Voucher` or a Dyson, stay blank. A Status column after Value shows Unclaimed, Claimed, Submitted, In progress, or Void for every signed-in viewer of a winner list. Admins change a status from the coloured pill dropdown on `/admin`; the new value saves immediately. Designers and staff see the pill only. Each win can also keep two notes on the Status tab: a designer note that the signed-in designer can add or edit on `/id`, and an internal admin note that is never sent to designers. Admins edit both notes on `/admin`. Saving a note does not change the win status. Admins can also import the old redemption-form CSV from `/admin/status-import`. The winner list is a snapshot: the service pulls every configured source when it starts, again every Monday at 19:00 Asia/Singapore, and when an admin uses **Refresh now**. Pages keep showing the last snapshot while a refresh runs. A failed pull keeps the last good list. Designer claim pages read the spin Entries and Claims tabs from a short cache (about 3 minutes) that is cleared as soon as this app writes a claim. Status tab reads use the same short cache and are cleared as soon as this app writes a status. Admin account checks use an in-memory copy of the Admins tab, refreshed after every account write and at least every 10 minutes. Each encrypted file is base64 of a 12-byte IV plus AES-256-GCM ciphertext and tag (no extra data). `DATA_KEY` is the base64 form of the 32-byte key.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export ADMIN_OWNER_EMAILS="owner@example.com"
export SESSION_SECRET="choose-a-long-random-string"
export DATA_KEY="base64-32-byte-key"
export SUPABASE_URL="https://your-project.supabase.co"
export SUPABASE_SERVICE_ROLE_KEY="service-role-key"
# Optional. Same names as the spin site. Share the sheet with the service
# account as Viewer for history reads. Claim writes need Editor, and the
# service account must be allowed to add the Claims, Admins, Activity, and Status tabs.
# export GOOGLE_SHEETS_ID="spreadsheet-id"
# export GOOGLE_SERVICE_ACCOUNT_EMAIL="reader@….iam.gserviceaccount.com"
# export GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"
# Claim links stay closed until CLAIM_LINK_SECRET matches the spin site.
# export CLAIM_LINK_SECRET="same-secret-as-the-spin-site"
# export CLAIM_BASE_URL="https://history.renofiesta.sg"
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-43123}"
```

The app still starts if those variables are missing. Admin account sign-in needs `ADMIN_OWNER_EMAILS` (or an existing Admins tab) and mail so set-password links can be sent. Optional `VIEWER_PASSWORD` lets lookup staff sign in without admin pages. Designer phone maps stay empty until `data/designer_constants.json.enc.b64.txt` can be decrypted. Health check: `GET /healthz`.

## Admin accounts

1. Set `ADMIN_OWNER_EMAILS` to the owner address or addresses.
2. Open `/login/admin` and use **Forgot password**. The owner receives a single-use link that expires in 24 hours.
3. After the password is set, any signed-in admin can open `/admin/accounts` to create another admin, disable or enable an account, or send a reset link. Owner accounts cannot be disabled.
4. `/admin/activity` lists designer, admin, and system events. `/admin/account` lets an admin change their own password.

Passwords must be at least 8 characters and are stored only as scrypt hashes. Common passwords are rejected. Reset and invite emails never include a password. Set-password links stay at `/login/set-password`. `/admin/login/code` redirects to `/login/admin`.

### Admins tab columns

`email`, `name`, `role`, `active`, `created_at`, `created_by`, `password_hash`, `password_version`, `reset_nonce`, `failed_logins`, `locked_until`

Existing rows are kept. Missing new columns are filled on the next write.

### Activity tab columns

`timestamp` (SGT ISO), `actor_type` (`designer` / `admin` / `system`), `actor_email`, `action`, `target`, `result` (`ok` / `failed` / `blocked`), `ip` (hashed), `detail`

The header is created if the tab is empty. Codes, passwords, tokens, full phone numbers, and message bodies are not written. Activity rows are queued and written in batches so a Sheets failure while logging does not block sign-in or claims. Failed writes retry and log the HTTP status code.

### Status tab columns

`win_id`, `status` (`unclaimed` / `claimed` / `submitted` / `in_progress` / `void`), `source` (`import` / `admin`), `updated_at` (SGT ISO), `updated_by`, `note`, `event`, `firm`, `homeowner`, `prize`, `homeowner_phone_last4`, `designer_note`, `designer_note_updated_at`, `designer_note_updated_by`, `admin_note`, `admin_note_updated_at`, `admin_note_updated_by`

The header is created if the tab is missing. Existing rows stay in place. New note columns are read by header name and written at the end, so older Status rows keep their earlier values. Displayed status prefers an admin row, then the claim-system status for a spin win, then an imported form status, otherwise Unclaimed. Designer notes are plain text up to 500 characters. Admin notes use the same limit and stay on admin pages only.

## Manual test checklist

- Designer `/login` still asks for email and phone, then a 6-digit code at `/login/code`, and `/id` shows that designer’s wins from every source, with **Click here to claim** on each unclaimed win.
- Admin `/login/admin` accepts email and password. A wrong password shows a generic error. Five failures lock the account for 15 minutes.
- Old `/id/login` and `/id/login/code` redirect to the new designer paths. `/admin/login/code` redirects to `/login/admin`.
- Owner with no password uses Forgot password, sets a password from the email link, and signs in.
- Create an admin, open the set-password link once, confirm a second use fails.
- Disable that admin and confirm they cannot sign in. Confirm an owner cannot be disabled.
- Change a password on `/admin/account` and confirm another browser session is signed out.
- Confirm `/admin/activity` lists the events above, masks phones to the last 4 digits, and can export CSV.
- Confirm a designer session still cannot open claim pages for another designer, or admin pages.
- Confirm `/` opens designer sign-in, `/admin` opens admin sign-in, and a session ends after 24 hours or 60 minutes of inactivity.
- Confirm the Status column appears after Value on `/admin`, staff lookup results, and `/id`, and that only an admin can save a new status.
- Confirm `/admin` shows Note for designer and Admin note (Internal, admins only), each saving on its own without changing status. Confirm `/id` lets the signed-in designer save a designer note on their own wins, and that admin notes never appear there.
- Upload a fake redemption-form CSV on `/admin/status-import`, check the dry-run preview, then apply and confirm a second apply does not change admin or claim statuses.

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
| `ADMIN_OWNER_EMAILS` | Comma-separated owner emails seeded onto the Admins tab. Default none until set. Owners cannot be disabled |
| `VIEWER_PASSWORD` | Optional lookup-only sign-in |
| `SESSION_SECRET` | Signs the session and lookup cookies |
| `SESSION_MAX_AGE_HOURS` | Optional. Absolute sign-in lifetime in hours. Default `24` |
| `SESSION_IDLE_MINUTES` | Optional. Idle sign-out in minutes. Default `60` |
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

Access logs stay on the app logger, which records the path, status, and duration without claim tokens.

Free instances sleep after a quiet period. The list is rebuilt on the next boot.
