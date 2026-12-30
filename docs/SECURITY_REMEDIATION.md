# Security remediation notes

This note records the 23 Dec 2026 audit follow-up. It contains no secret values, tokens, cookies, or personal data.

Code in this change set closes the items that can be fixed in the repository. The actions below still need Fu Jia to confirm or carry out on GitHub, Render, Cloudflare, and Supabase. Do not paste live secrets into Git, tickets, or chat.

## Manual actions waiting on Fu Jia

1. **Rotate `ADMIN_PASSWORD`.** HTTP Basic Auth has been removed, but the shared admin password should still be rotated on Render after this change is deployed.
2. **Rotate `SESSION_SECRET`.** Cookie-jar files `cj` and `cj2` were committed. Anyone who copied those files may still hold session material until the signing secret is rotated. Rotation signs everyone out.
3. **Purge `cj` and `cj2` from Git history**, only after Fu Jia confirms. This pull request deletes the files from HEAD and ignores them going forward. It does **not** rewrite history.
4. **Make the GitHub repository private.** `idlah-fujia/lucky-draw-history` is currently public.
5. **Protect `main` and require CI.** `main` is currently unprotected. This change adds a GitHub Actions pytest workflow. After it lands, require pull requests, dismiss stale reviews if desired, and require that test workflow on `main`.
6. **Put `history.renofiesta.sg` behind Cloudflare Access** and close the direct `*.onrender.com` origin bypass. On the Render service, set `renderSubdomainPolicy` so the `onrender.com` hostname is disabled or restricted, and use `ipAllowList` so only Cloudflare (or another trusted front door) can reach the origin.
7. **Move Supabase off the `service_role` key** onto a least-privilege read-only role or a scoped RPC. Details are below.
8. **Move `data/*.enc.b64.txt` out of Git** into Render environment variables or private storage, then delete the files from the repository in a later change. Do not delete them from the live service until the replacement is in place.
9. **Optional after origin lockdown:** set `VIEWER_PASSWORD` if lookup-only staff should not share the admin password, and set `TRUST_CF_CONNECTING_IP=1` only after direct origin bypass is closed.

## H-6 — least-privilege Supabase reads

`app/sb.py` issues **GET only** against `{SUPABASE_URL}/rest/v1/{path}` with `Range` paging. It never writes.

The live refresh path reads:

| Table | Query | Columns used |
| --- | --- | --- |
| `events` | `events?select=*` and `events?select=name` | `id`, `code`, `name` (the `select=*` call currently asks for every column) |
| `attendees` | `attendees?select=id,event_id,name,phone,lucky_draw,lucky_draw_enrolled&or=(lucky_draw.not.is.null,lucky_draw_enrolled.eq.true)` | `id`, `event_id`, `name`, `phone`, `lucky_draw`, `lucky_draw_enrolled` |
| `attendees_rf23_draft_backup` | same select/filter as `attendees` | same columns |
| `audit_log` | `audit_log?action=eq.lucky_draw&select=event_id,attendee_id,detail,created_at&order=created_at.asc` | `event_id`, `attendee_id`, `detail`, `created_at`, plus the `action` filter |

A replacement credential needs:

- `SELECT` on those four tables only
- permission to read the listed columns
- no `INSERT`, `UPDATE`, `DELETE`, or DDL
- no access to other schemas or storage buckets
- GET (and `Range`) on `/rest/v1/` for those tables, or a single read-only RPC that returns the same row shapes

Suggested migration:

1. Create a Postgres role such as `lucky_draw_reader` with `LOGIN` / a dedicated JWT role, `GRANT SELECT` on the four tables, and RLS policies that allow that role to read the needed rows.
2. Narrow `events?select=*` to `events?select=id,code,name` in a later code change if the role is column-scoped.
3. Issue a key for that role, store it as a Render secret, and switch the app off `SUPABASE_SERVICE_ROLE_KEY`.
4. Confirm a refresh still builds the same winner list, then revoke the service-role key from this service.

Until that cutover, keep the current env var so live Renocode reads continue to work. The app already prefers `SUPABASE_SERVICE_ROLE_KEY` when it is set, and otherwise decrypts `data/supabase_key.enc.b64.txt` with `DATA_KEY`.

## M-2 — HSTS and origin bypass

The app now sends `Strict-Transport-Security: max-age=31536000; includeSubDomains` on HTTPS requests, including requests that arrive with `X-Forwarded-Proto: https` from Render.

HSTS does not stop someone who opens the Render hostname directly. After Cloudflare Access is in front of `history.renofiesta.sg`:

- disable or restrict the `*.onrender.com` hostname (`renderSubdomainPolicy`)
- restrict inbound traffic to Cloudflare (`ipAllowList`)
- only then consider trusting `CF-Connecting-IP`

## M-3 — encrypted files in Git

Runtime loading, unchanged unless an override is set:

- `SUPABASE_SERVICE_ROLE_KEY` if set, else decrypt `data/supabase_key.enc.b64.txt` with `DATA_KEY`
- decrypt `data/pre_renocode.csv.enc.b64.txt` with `DATA_KEY`
- decrypt `data/designer_constants.json.enc.b64.txt` with `DATA_KEY` when the file is present

Optional encrypted env overrides, same AES-256-GCM payload format as the files, used before the files:

- `PRE_RENOCODE_CSV_ENC`
- `DESIGNER_CONSTANTS_ENC`

Leave the files in the repository until those env vars (or private storage) are populated on Render and a refresh succeeds. Then remove the files from Git in a follow-up change. History purge is a separate, confirmed step.

## M-7 — roles, audit log, rate-limit IP

- `ADMIN_PASSWORD` (or `APP_PASSWORD` fallback) remains full admin. Existing Render setup keeps working.
- Optional `VIEWER_PASSWORD` allows `/`, `/lookup`, `/results`, and logout only. Viewers receive 403 on `/admin` and `/admin/refresh`. Homeowner-only numbers stay sealed.
- If `ADMIN_PASSWORD` is unset, sign-in stays closed even when `VIEWER_PASSWORD` is set.
- Access logs record timestamp, event, role, method, path, status, and client IP. They do not record passwords, cookies, phone numbers, names, or query strings.
- Rate limiting still uses the rightmost `X-Forwarded-For` hop by default. `CF-Connecting-IP` is used only when `TRUST_CF_CONNECTING_IP` is `1`, `true`, `yes`, or `on`. Leave that flag off while the origin can be reached without Cloudflare.

## L-4 — CSRF

HTML POST forms carry a synchronizer token in `ldh_csrf` plus a hidden `csrf_token` field. State-changing requests also reject `Sec-Fetch-Site: cross-site` and an `Origin` that does not match `Host` / `X-Forwarded-Host` on the current scheme. Render proxy headers and local TestClient hosts are accepted when they match the request.

## L-1 / L-2 — repository settings

These are documentation only. This change does not alter visibility or branch protection.

- Switch the repository from public to private.
- Protect `main`: require a pull request, block force-push, and require status checks.
- Keep CI running the pytest suite on pull requests and on `main`.
