# TaskBot (self-hosted)

A small task tracker for Josh, JB, and Zach, plus the Bloom & Rose Deli phone
switchboard, in one Docker stack on Unraid.

- **SQLite is the single source of truth** for tasks. The web UI
  (`tasks.thebloomandrose.com`) is the primary interface: list by user, add for
  anyone, edit text/owner, complete, soft-delete, and an admin purge.
- **Daily digest** — APScheduler fires at 6:30 PM ET (+ random 0–120 min) and
  builds each person's numbered list from the DB. SMS is **dormant by default**
  (`SMS_ENABLED=false`): the digest *logs* exactly what it would text, sending
  nothing, so correctness is verifiable without Twilio credits.
- **Bloom & Rose switchboard** (always live, independent of `SMS_ENABLED`):
  inbound-call conference bridge + forward, voicemail, call/voicemail alerts,
  Wave MFA capture, the customer auto-reply, and `/sms/send` + `/sms/alert`.

> v2 removed Discord entirely. The DB replaced the Discord threads + JSON state.
> The old desktop Discord client and Cloud-Function history live under `legacy/`.

---

## Architecture

```
tasks.thebloomandrose.com ──NPM──> taskbot-web ──HTTP /api/*──> taskbot ──> /data/tasks.db
                                     (no DB access)     (single DB writer, APScheduler, Twilio)
switchboard.thebloomandrose.com ──(Twilio webhooks)──────────> taskbot
```

Two containers in Portainer stack 217:

| Service | Role | Port | Data |
|---|---|---|---|
| `taskbot` | server: CRUD API, digest scheduler, reply-to-complete, switchboard | 8080 | `/data/tasks.db` (rw) |
| `taskbot-web` | web UI; calls the server API over `taskbot_default` | none (NPM by name) | none |

The server is the **only** DB writer; the web UI never opens the DB file
(`/mnt/user` is FUSE shfs — multi-process SQLite writers are unsafe there).

---

## Data model (`/data/tasks.db`)

`tasks(id, owner[josh|jb|zach], text, status[open|done|deleted], source[web|sms|import],
created_by, created_at, updated_at, completed_at, deleted_at, added_date, due_date)`. Soft delete only;
the admin purge hard-deletes rows deleted >30 days ago. `digest_item(owner, position,
task_id, sent_at)` snapshots the SMS numbering so a texted-back number resolves to the
exact task.

`added_date` and `due_date` are Eastern calendar dates (`YYYY-MM-DD`). `added_date`
defaults to the day a task is created and is editable; `due_date` is optional.
`created_at` stays the untouched insert time. An older DB gains both columns
automatically at server start, with `added_date` filled from `created_at`. The digest
appends only the due date: `(due 12/28)` or `(OVERDUE 12/20)`.

---

## Configuration (env)

| Key | Service | Notes |
|---|---|---|
| `DB_PATH` | taskbot | default `/data/tasks.db` |
| `INTERNAL_API_KEY` | both | shared secret; web sends it as `X-Internal-Key`. `openssl rand -hex 32` |
| `TASKBOT_API_URL` | taskbot-web | `http://taskbot:8080` |
| `SMS_ENABLED` | taskbot | gates ONLY the digest + reply. Default `false` |
| `APP_PASSWORD` | taskbot-web | shared web login (unchanged) |
| `SESSION_SECRET` | taskbot-web | signs the session cookie |
| `TWILIO_SID/AUTH/FROM`, `TWILIO_API_KEY/SECRET` | taskbot | Twilio |
| `FORWARD_NUMBER`, `SMS_SECRET` | taskbot | switchboard |
| `PHONE_JOSH/JB/ZACH` | taskbot | E.164 |
| `BASE_URL`, `PORT`, `MFA_CODE_FILE`, `TZ` | taskbot | server |

See `server/.env.example`. Secrets live in the Portainer stack env, never in the repo.

---

## Endpoints

Task CRUD (internal, requires `X-Internal-Key`): `GET /api/tasks?status=`,
`POST /api/tasks`, `POST /api/tasks/<id>/edit|complete|delete`, `POST /api/tasks/purge`.

Digest / SMS / voice: `POST /send` (`?user=`), `POST /trigger`, `POST /reply`,
`POST /sms`, `POST /sms/send`, `POST /sms/alert`, `POST /voice`, `/voice/bridge`,
`/voice/voicemail`, `/voice/voicemail-handler`, `GET /health`.

---

## File structure

```
server/   main.py · tasks_api.py · db.py · digest.py · reply.py · messaging.py
          sms/{provider,twilio_provider}.py · voice.py · config.py · dates.py · Dockerfile
web/      app.py · api_client.py · auth.py · templates/ · static/ · test_app.py · Dockerfile
scripts/  import_from_discord.py (one-shot Phase-2 import) · backup_db.sh (nightly SQLite backup)
docker-compose.yml   legacy/ (old desktop client)
```

## Build & deploy

Push to `main` → GitHub Actions build & push both images to GHCR → pin the new
digests in Portainer stack 217 and redeploy. Web UI deploy details in
[`web/DEPLOY.md`](web/DEPLOY.md). Self-tests: `python web/test_app.py` (87 checks,
no live Twilio/LAN needed).

## Backups

`scripts/backup_db.sh` takes a nightly online SQLite backup (consistent, not a raw
cp) to `/mnt/user/br-backups/`, 14-day rotation, ntfy alert on failure. Install as
an Unraid User Script on a nightly schedule.

## Re-enabling SMS later

1. Restore the Twilio account (currently suspended) or set new provider creds.
2. Set `SMS_ENABLED=true` on the `taskbot` service and redeploy.
   The digest and reply-to-complete go live immediately; the switchboard was never
   gated. To swap providers, add a `SmsProvider` implementation in `server/sms/`.
