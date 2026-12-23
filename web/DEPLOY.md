# TaskBot Web UI — Deploy Runbook

Hostname: **tasks.thebloomandrose.com** · Container: **taskbot-web** · **No published host port**
Stack: existing **taskbot** stack (Portainer 217) · Image: `ghcr.io/jmlankford/discord-todo-local-web`

Everything below runs on **your** side (LAN / Cloudflare / Portainer). The image is
published by the repo's Actions (`Build & Push Web UI to ghcr.io`).

## Networking model — no published host port

`taskbot-web` publishes **nothing** on the Unraid host interface. NPM reaches it by
**container name** over `nginx_default`; the web UI reaches the server by name over
`taskbot_default`:

```
Cloudflare Tunnel → NPM (nginx_default) → taskbot-web:8080
                                              │  HTTP /api/* (X-Internal-Key)
                                              └→ taskbot:8080  (taskbot_default)
```

`taskbot-web` joins **two** networks:

| Network | Why |
|---|---|
| `default` (`taskbot_default`) | resolve + call `taskbot:8080` (the API) |
| `nginx_default` (`external: true`) | NPM can resolve `taskbot-web` |

The web UI holds **no data mount** — it is a pure API client of `taskbot`.

---

## 1. Stack env (Portainer 217)

The web UI needs three env vars (plus `PORT`/`TZ`). `INTERNAL_API_KEY` **must match**
the value on the `taskbot` service — it authenticates the web→server API calls.

- `TASKBOT_API_URL=http://taskbot:8080`
- `INTERNAL_API_KEY` — shared secret, same as on `taskbot` (`openssl rand -hex 32`)
- `APP_PASSWORD` — shared login password (unchanged from before)
- `SESSION_SECRET` — random, `openssl rand -hex 32`

```yaml
  taskbot-web:
    image: ghcr.io/jmlankford/discord-todo-local-web@sha256:<pin-the-digest>
    container_name: taskbot-web
    restart: unless-stopped
    # no ports:, no volumes: — pure API client
    environment:
      TASKBOT_API_URL: "http://taskbot:8080"
      INTERNAL_API_KEY: ${INTERNAL_API_KEY}
      APP_PASSWORD: ${APP_PASSWORD}
      SESSION_SECRET: ${SESSION_SECRET}
      PORT: "8080"
      TZ: "America/New_York"
    networks:
      - default
      - nginx_default

networks:
  nginx_default:
    external: true
```

Deploy the stack (this redeploys both services onto the v2 images).

---

## 2. NPM proxy host

- Domain: `tasks.thebloomandrose.com`
- Scheme: `http` · **Forward host: `taskbot-web`** · **Forward port: `8080`**
- Block Common Exploits: on · **SSL** → Let's Encrypt via DNS-01 · Force SSL on

## 3. Cloudflare DNS

- CNAME `tasks` → `f280cb78-3750-4782-a5fd-dd27e20ed870.cfargotunnel.com`, Proxied.

## 4. Tunnel ingress (homelab tunnel)

`originServerName` is mandatory — without it NPM's TLS handshake 502s:

```yaml
  - hostname: tasks.thebloomandrose.com
    service: https://192.168.1.165:35443
    originRequest:
      noTLSVerify: true
      originServerName: tasks.thebloomandrose.com
```

---

## 5. Verify (checklist)

**Routing:**

```bash
docker network inspect nginx_default --format '{{range .Containers}}{{.Name}} {{end}}'  # taskbot-web present
docker exec npm getent hosts taskbot-web                                                 # resolves on 172.20.0.0/16
docker exec npm curl -sS -o /dev/null -w '%{http_code}\n' http://taskbot-web:8080/       # 200/302
docker exec taskbot-web curl -sS -o /dev/null -w '%{http_code}\n' http://taskbot:8080/health  # 200
docker ps --format '{{.Names}}\t{{.Ports}}' | grep taskbot                               # taskbot-web has NO host port
```

**Application:**

- [ ] `https://tasks.thebloomandrose.com` loads over HTTPS
- [ ] Wrong password rejected; correct admits; session survives a reload
- [ ] All three lists load (served from `/api/tasks`) — if they error, check that
      `INTERNAL_API_KEY` matches on both services
- [ ] Existing tasks show an Added date; sorting by Task / Added / Due works
- [ ] Add / edit (text, owner, added date, due date) / complete / delete work for each user
- [ ] Admin → purge removes only tasks deleted >30 days ago
- [ ] Digest dry run: `curl -X POST http://192.168.1.165:8090/send?user=Josh` then
      `docker logs taskbot` shows the logged (not sent) list while `SMS_ENABLED=false`
- [ ] `docker ps` shows both `taskbot` and `taskbot-web` up
```
