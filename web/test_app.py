"""
TaskBot v2 self-tests — no live Twilio/LAN, DB in a temp file.

Run:  python web/test_app.py   (inside the image, or anywhere the deps exist)

Covers:
  - Auth: wrong/right password, session, per-IP rate-limit lockout, real-client-IP
    keying (unchanged from the Discord era — auth.py didn't change).
  - DB layer: add/list/edit/complete/soft-delete/purge, owner validation,
    digest snapshot + resolve.
  - Internal API: key required (fail closed), CRUD happy paths.
  - Digest: SMS-disabled logs & snapshots (no send); SMS-enabled sends.
  - Reply-to-complete: dormant = no-op (no DB change); enabled = completes.
  - Web UI: routes drive the API client; index renders grouped tasks.
"""

import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "server"))
sys.path.insert(0, _HERE)

# Env BEFORE importing anything that reads it at import time.
_TMP = tempfile.mkdtemp(prefix="taskbot-test-")
os.environ["DB_PATH"] = os.path.join(_TMP, "tasks.db")
os.environ["APP_PASSWORD"] = "correct horse battery"
os.environ["SESSION_SECRET"] = "test-secret-not-real"
os.environ["INTERNAL_API_KEY"] = "test-internal-key"
os.environ["SMS_ENABLED"] = "false"
os.environ["PHONE_JOSH"] = "+15550001"
os.environ["PHONE_JB"] = "+15550002"
os.environ["PHONE_ZACH"] = "+15550003"

import config          # noqa: E402
import db              # noqa: E402
import digest          # noqa: E402
import reply           # noqa: E402
import messaging       # noqa: E402
import main            # noqa: E402  (server app, registers the API blueprint, inits DB)
import auth            # noqa: E402
import api_client      # noqa: E402
import app as webapp   # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

PASS = FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}")
        raise AssertionError(name)


def _reset_db():
    conn = db._connect()
    try:
        conn.execute("DELETE FROM digest_item")   # child first (FK -> tasks)
        conn.execute("DELETE FROM tasks")
        conn.commit()
    finally:
        conn.close()


# ── Auth (unchanged) ──────────────────────────────────────────────────────────
def test_auth():
    print("\n[auth]")
    webapp.app.config["TESTING"] = True
    auth._attempts.clear()
    c = webapp.app.test_client()
    check("index redirects to /login when not authed",
          c.get("/").status_code == 302)
    check("wrong password -> 401",
          c.post("/login", data={"password": "nope"}).status_code == 401)
    r = c.post("/login", data={"password": "correct horse battery"})
    check("correct password -> redirect", r.status_code == 302 and r.headers["Location"].endswith("/"))
    r2 = webapp.app.test_client().post("/login", data={"password": "correct horse battery"})
    ck = r2.headers.get("Set-Cookie", "")
    check("cookie HttpOnly", "HttpOnly" in ck)
    check("cookie Secure", "Secure" in ck)
    check("cookie SameSite=Lax", "SameSite=Lax" in ck)


def test_rate_limit():
    print("\n[rate limit]")
    auth._attempts.clear()
    c = webapp.app.test_client()
    for _ in range(5):
        c.post("/login", data={"password": "x"})
    check("locks out after 5 failures (429)",
          c.post("/login", data={"password": "x"}).status_code == 429)
    check("correct password refused during lockout",
          c.post("/login", data={"password": "correct horse battery"}).status_code == 429)
    auth._attempts.clear()


def test_client_ip_source():
    print("\n[client ip: real client, not the proxy]")
    with webapp.app.test_request_context(
        "/login", headers={"CF-Connecting-IP": "203.0.113.7",
                           "X-Forwarded-For": "198.51.100.9, 172.20.0.1"},
        environ_base={"REMOTE_ADDR": "172.20.0.1"}):
        check("CF-Connecting-IP wins", auth.client_ip() == "203.0.113.7")
    with webapp.app.test_request_context(
        "/login", headers={"X-Forwarded-For": "198.51.100.9, 172.20.0.1"},
        environ_base={"REMOTE_ADDR": "172.20.0.1"}):
        check("falls back to leftmost XFF", auth.client_ip() == "198.51.100.9")


# ── DB layer ──────────────────────────────────────────────────────────────────
def test_db_crud():
    print("\n[db crud]")
    _reset_db()
    a = db.add_task("josh", "Buy milk")
    b = db.add_task("Josh", "Call bank", source="import")   # display name normalizes
    check("add returns ids", isinstance(a, int) and isinstance(b, int))
    check("invalid owner rejected", _raises(lambda: db.add_task("nobody", "x")))
    check("empty text rejected", _raises(lambda: db.add_task("josh", "   ")))

    openj = db.list_tasks(owner="josh", status="open")
    check("two open tasks for josh, oldest-first", [t["text"] for t in openj] == ["Buy milk", "Call bank"])

    check("edit text + owner", db.edit_task(a, text="Buy oat milk", owner="jb"))
    check("moved to jb", db.get_task(a)["owner"] == "jb" and db.get_task(a)["text"] == "Buy oat milk")

    check("complete", db.complete_task(b))
    check("done has completed_at", db.get_task(b)["status"] == "done" and db.get_task(b)["completed_at"])
    check("complete again is a no-op (already done)", db.complete_task(b) is False)

    check("soft delete", db.soft_delete_task(a))
    g = db.get_task(a)
    check("row still present, status=deleted", g is not None and g["status"] == "deleted" and g["deleted_at"])

    check("grouped open excludes done+deleted", db.list_grouped("open") == {"josh": [], "jb": [], "zach": []})


def test_db_purge():
    print("\n[db purge: only old deleted]")
    _reset_db()
    old = db.add_task("zach", "ancient")
    new = db.add_task("zach", "recent")
    db.soft_delete_task(old)
    db.soft_delete_task(new)
    # Stale digest snapshot STILL references both (FK digest_item->tasks). This is
    # the production trap: if the scheduler was down >30d, purge must clear the
    # snapshot row too or the delete hits a FK violation.
    db.snapshot_digest("zach", [(1, old), (2, new)])
    # backdate the 'old' deletion 40 days
    conn = db._connect()
    conn.execute("UPDATE tasks SET deleted_at=datetime('now','-40 days') WHERE id=?", (old,))
    conn.commit(); conn.close()
    n = db.purge_deleted(older_than_days=30)
    check("purged exactly the 40-day-old deleted row (despite stale snapshot)", n == 1)
    check("old row gone", db.get_task(old) is None)
    check("recent deleted row kept", db.get_task(new) is not None)


def test_digest_snapshot():
    print("\n[digest snapshot/resolve]")
    _reset_db()
    t1 = db.add_task("josh", "one")
    t2 = db.add_task("josh", "two")
    db.snapshot_digest("josh", [(1, t1), (2, t2)])
    check("resolve #2 -> t2", db.resolve_digest("josh", 2) == t2)
    check("resolve missing -> None", db.resolve_digest("josh", 9) is None)
    check("has_digest true", db.has_digest("josh") is True)


# ── Internal API ──────────────────────────────────────────────────────────────
def test_api_key_required():
    print("\n[api: fail closed without key]")
    _reset_db()
    c = main.app.test_client()
    check("no key -> 401", c.get("/api/tasks").status_code == 401)
    check("wrong key -> 401",
          c.get("/api/tasks", headers={"X-Internal-Key": "nope"}).status_code == 401)
    check("right key -> 200",
          c.get("/api/tasks", headers={"X-Internal-Key": "test-internal-key"}).status_code == 200)


def test_api_crud():
    print("\n[api: crud]")
    _reset_db()
    c = main.app.test_client()
    h = {"X-Internal-Key": "test-internal-key"}
    r = c.post("/api/tasks", json={"owner": "jb", "text": "ship it"}, headers=h)
    check("create -> 201 with id", r.status_code == 201 and "id" in r.get_json())
    tid = r.get_json()["id"]
    r = c.get("/api/tasks?status=open", headers=h)
    check("listed under jb", r.get_json()["groups"]["jb"][0]["text"] == "ship it")
    check("complete", c.post(f"/api/tasks/{tid}/complete", headers=h).get_json()["ok"] is True)
    check("bad owner -> 400",
          c.post("/api/tasks", json={"owner": "x", "text": "y"}, headers=h).status_code == 400)


# ── Digest gating ─────────────────────────────────────────────────────────────
class _FakeProvider:
    def __init__(self): self.sent = []
    def send(self, to, body): self.sent.append((to, body)); return "SM_fake"
    def validate_webhook(self, *a, **k): return True


def test_digest_disabled_logs_no_send():
    print("\n[digest: SMS disabled -> snapshot, no send]")
    _reset_db()
    config.SMS_ENABLED = False
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    db.add_task("josh", "alpha"); db.add_task("josh", "beta")
    digest.run_digest()
    check("nothing sent while disabled", fake.sent == [])
    check("snapshot still written", db.resolve_digest("josh", 1) is not None)


def test_digest_enabled_sends():
    print("\n[digest: SMS enabled -> sends]")
    _reset_db()
    config.SMS_ENABLED = True
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    db.add_task("josh", "alpha")
    digest.run_digest(only_user="Josh")
    check("sent one list to Josh's phone", any(to == "+15550001" for to, _ in fake.sent))
    check("list text includes the task", any("alpha" in b for _, b in fake.sent))
    config.SMS_ENABLED = False


# ── Reply-to-complete ─────────────────────────────────────────────────────────
def test_reply_dormant_noop():
    print("\n[reply: dormant = no-op]")
    _reset_db()
    config.SMS_ENABLED = False
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    t1 = db.add_task("josh", "do thing")
    digest.run_digest(only_user="Josh")       # builds snapshot
    reply.handle_reply("+15550001", "1")
    check("task NOT completed while dormant", db.get_task(t1)["status"] == "open")
    check("no confirmation sent", fake.sent == [])


def test_reply_enabled_completes():
    print("\n[reply: enabled completes the right task]")
    _reset_db()
    config.SMS_ENABLED = True
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    t1 = db.add_task("josh", "first")
    t2 = db.add_task("josh", "second")
    digest.run_digest(only_user="Josh")
    reply.handle_reply("+15550001", "2")
    check("second task completed", db.get_task(t2)["status"] == "done")
    check("first task untouched", db.get_task(t1)["status"] == "open")
    check("updated list texted back", any("first" in b for _, b in fake.sent))
    config.SMS_ENABLED = False


def test_reply_owner_mismatch():
    print("\n[reply: reassigned task is not completable by the old owner]")
    _reset_db()
    config.SMS_ENABLED = True
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    t = db.add_task("josh", "shared task")
    digest.run_digest(only_user="Josh")       # snapshots josh #1 -> t
    db.edit_task(t, owner="jb")               # reassigned to JB after the digest
    reply.handle_reply("+15550001", "1")      # Josh texts "1"
    check("Josh's reply does NOT complete JB's reassigned task", db.get_task(t)["status"] == "open")
    config.SMS_ENABLED = False


def test_reply_numbers_stay_stable():
    print("\n[reply: numbers never shift between digests]")
    _reset_db()
    config.SMS_ENABLED = True
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    a, b, c = (db.add_task("josh", t) for t in ("task A", "task B", "task C"))
    digest.run_digest(only_user="Josh")
    reply.handle_reply("+15550001", "1")
    last = fake.sent[-1][1]
    check("updated list keeps original numbers", "2. task B" in last and "3. task C" in last)
    d = db.add_task("josh", "task D")
    reply.handle_reply("+15550001", "3")
    check("follow-up reply completes the task shown as #3",
          db.get_task(c)["status"] == "done" and db.get_task(b)["status"] == "open")
    check("new task gets the next unused number", "4. task D" in fake.sent[-1][1])
    reply.handle_reply("+15550001", "1")
    check("used number rejected, valid numbers listed", "2, 4" in fake.sent[-1][1])
    reply.handle_reply("+15550001", "2, 4")
    check("comma-separated reply completes both",
          db.get_task(b)["status"] == "done" and db.get_task(d)["status"] == "done")
    config.SMS_ENABLED = False


def test_reply_ignores_prose():
    print("\n[reply: a number inside a sentence completes nothing]")
    _reset_db()
    config.SMS_ENABLED = True
    fake = _FakeProvider(); messaging.get_provider = lambda: fake
    t = db.add_task("josh", "do thing")
    digest.run_digest(only_user="Josh")
    reply.handle_reply("+15550001", "back in 1 hour")
    check("task still open", db.get_task(t)["status"] == "open")
    config.SMS_ENABLED = False


def test_digest_one_failure_does_not_block_others():
    print("\n[digest: one failed send does not block the rest]")
    _reset_db()
    config.SMS_ENABLED = True

    class _JoshFails(_FakeProvider):
        def send(self, to, body):
            if to == "+15550001":
                raise RuntimeError("undeliverable")
            return super().send(to, body)

    fake = _JoshFails(); messaging.get_provider = lambda: fake
    check("failure is still reported", _raises(digest.run_digest))
    check("JB and Zach still got lists", [to for to, _ in fake.sent] == ["+15550002", "+15550003"])
    config.SMS_ENABLED = False


# ── Switchboard: one conference room per call ─────────────────────────────────
def test_calls_do_not_share_a_room():
    print("\n[voice: simultaneous callers get separate rooms]")
    import re
    import time
    import voice
    from twilio.request_validator import RequestValidator
    from sms.twilio_provider import TwilioProvider

    class _Calls(TwilioProvider):          # real signature validation, fake calls
        def __init__(self): super().__init__(); self.placed = []
        def place_call(self, to, url): self.placed.append(url); return "CA_fake"
        def send(self, to, body): return "SM_fake"

    fake = _Calls()
    saved = (config.TWILIO_AUTH, config.BASE_URL, main.get_provider, voice.get_provider)
    messaging.get_provider = main.get_provider = voice.get_provider = lambda: fake
    config.TWILIO_AUTH, config.BASE_URL = "test-token", "https://switchboard.example"
    c = main.app.test_client()

    def signed_post(url, params):
        sig = RequestValidator("test-token").compute_signature(url, params)
        return c.post(url[len(config.BASE_URL):], data=params, headers={"X-Twilio-Signature": sig})

    def room(resp): return re.search(r">([^<>]+)</Conference>", resp.get_data(as_text=True)).group(1)

    try:
        rooms = []
        for sid in ("CA111", "CA222"):
            r = signed_post(config.BASE_URL + "/voice", {"CallSid": sid, "From": "+15559999"})
            rooms.append(room(r))
            for _ in range(100):           # the forward leg is dialed on a thread
                if len(fake.placed) == len(rooms): break
                time.sleep(0.02)
            leg = signed_post(fake.placed[-1], {"CallSid": "CAoutbound"})
            check(f"forward leg for {sid} joins that caller's room",
                  leg.status_code == 200 and room(leg) == rooms[-1])
        check("two callers get different rooms", rooms[0] != rooms[1])
        check("unsigned bridge request rejected", c.post("/voice/bridge/CA111").status_code == 403)
    finally:
        config.TWILIO_AUTH, config.BASE_URL, main.get_provider, voice.get_provider = saved


# ── Web UI (API client stubbed) ───────────────────────────────────────────────
def _stub_web_api():
    """Replace api_client with an in-memory fake so the web app needs no server."""
    store = {"rows": [], "seq": [0]}

    def _list(status="open"):
        groups = {o: [] for o in config.OWNERS}
        for r in store["rows"]:
            if status == "all" or r["status"] == status:
                groups[r["owner"]].append(r)
        return {"groups": groups, "counts": {o: len(v) for o, v in groups.items()},
                "today": "2026-12-23"}

    def _add(owner, text, due_date=None):
        store["seq"][0] += 1
        store["rows"].append({"id": store["seq"][0], "owner": config.owner_of(owner),
                              "text": text, "status": "open",
                              "added_date": "2026-12-01", "due_date": due_date})
        return {"id": store["seq"][0]}

    def _find(tid): return next((r for r in store["rows"] if r["id"] == int(tid)), None)

    def _edit(tid, text=None, owner=None, added_date=None, due_date=None):
        r = _find(tid)
        if not r: return {"ok": False}
        if text is not None: r["text"] = text
        if owner: r["owner"] = config.owner_of(owner)
        if added_date: r["added_date"] = added_date
        if due_date is not None: r["due_date"] = due_date or None
        return {"ok": True}

    def _complete(tid):
        r = _find(tid)
        if r: r["status"] = "done"
        return {"ok": bool(r)}

    def _delete(tid):
        r = _find(tid)
        if r: r["status"] = "deleted"
        return {"ok": bool(r)}

    api_client.list_tasks = _list
    api_client.add_task = _add
    api_client.edit_task = _edit
    api_client.complete_task = _complete
    api_client.delete_task = _delete
    api_client.purge = lambda days=30: {"purged": 0}
    return store


def _authed():
    auth._attempts.clear()
    c = webapp.app.test_client()
    c.post("/login", data={"password": "correct horse battery"})
    return c


def test_web_routes():
    print("\n[web: CRUD routes drive the API]")
    store = _stub_web_api()
    c = _authed()

    c.post("/add", data={"owner": "josh", "text": "mow lawn"}, follow_redirects=False)
    check("add created a row via the client", store["rows"] and store["rows"][0]["text"] == "mow lawn")
    tid = store["rows"][0]["id"]

    html = c.get("/").get_data(as_text=True)
    check("index renders the task under Josh", "mow lawn" in html)

    c.post("/edit", data={"id": tid, "text": "mow back lawn", "owner": "jb"})
    check("edit updated text + owner", _find_row(store, tid)["text"] == "mow back lawn"
          and _find_row(store, tid)["owner"] == "jb")

    c.post("/complete", data={"id": tid})
    check("complete set status done", _find_row(store, tid)["status"] == "done")

    c.post("/add", data={"owner": "zach", "text": "sign"}, follow_redirects=False)
    zid = [r for r in store["rows"] if r["owner"] == "zach"][0]["id"]
    c.post("/delete", data={"id": zid})
    check("delete set status deleted", _find_row(store, zid)["status"] == "deleted")

    check("bad add (unknown owner) flashed, no row",
          c.post("/add", data={"owner": "nobody", "text": "x"}, follow_redirects=True).status_code == 200)


def test_migration():
    print("\n[db: a v1 database gains the date columns]")
    import sqlite3
    path, original = os.path.join(_TMP, "v1.db"), config.DB_PATH
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
            text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', source TEXT NOT NULL,
            created_by TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            completed_at TEXT, deleted_at TEXT);
        INSERT INTO tasks (owner,text,source,created_at,updated_at) VALUES
            ('josh','late night','web','2026-10-23T01:30:00.123456+00:00','x'),
            ('jb','import','import','2026-10-22T15:00:00+00:00','x');
        PRAGMA user_version=1;""")
    conn.close()
    try:
        config.DB_PATH = path
        db.init_db()
        late = db.list_tasks(owner="josh")[0]
        check("added date is the Eastern day, not the UTC day", late["added_date"] == "2026-10-22")
        check("created_at untouched, due date empty",
              late["created_at"] == "2026-10-23T01:30:00.123456+00:00" and late["due_date"] is None)
        db.edit_task(late["id"], added_date="2026-01-02")
        db.init_db()
        check("restarting keeps an edited added date", db.get_task(late["id"])["added_date"] == "2026-01-02")
    finally:
        config.DB_PATH = original


def test_dates():
    print("\n[dates: stored, edited, cleared, validated through the API]")
    _reset_db()
    c = main.app.test_client()
    h = {"X-Internal-Key": "test-internal-key"}
    post = lambda path, body: c.post("/api/tasks" + path, json=body, headers=h)
    a = post("", {"owner": "josh", "text": "a", "due_date": "2026-12-28"}).get_json()["id"]
    b = post("", {"owner": "josh", "text": "b", "due_date": None}).get_json()["id"]
    check("added date defaults to today", db.get_task(a)["added_date"] == db.today_et())
    check("due date stored, optional", (db.get_task(a)["due_date"], db.get_task(b)["due_date"]) == ("2026-12-28", None))
    post(f"/{a}/edit", {"text": "a2"})
    check("editing text leaves dates alone", db.get_task(a)["due_date"] == "2026-12-28")
    post(f"/{b}/edit", {"added_date": "2020-01-01"})
    check("added date editable and drives default order", [t["id"] for t in db.list_tasks("josh")] == [b, a])
    post(f"/{a}/edit", {"due_date": ""})
    check("empty due date clears it", db.get_task(a)["due_date"] is None)
    check("bad dates rejected", all(
        post(f"/{a}/edit", {f: v}).status_code == 400
        for f, v in (("due_date", "2026-02-30"), ("due_date", "12/28"), ("added_date", ""))))


def test_due_date_in_sms():
    print("\n[sms: due date appended, added date never]")
    today = "2026-12-23"
    def line(due): return messaging.format_task_list(
        "Josh", [(1, {"text": "x", "due_date": due, "added_date": "2026-11-05"})], today).split("\n")[1]
    check("future", line("2026-12-28") == "1. x (due 12/28)")
    check("today is not overdue", line(today) == "1. x (due 12/23)")
    check("past", line("2026-12-20") == "1. x (OVERDUE 12/20)")
    check("another year is spelled out", line("2027-01-05") == "1. x (due 1/5/27)")
    check("none", line(None) == "1. x")


def test_web_dates_and_sort():
    print("\n[web: dates and sorting]")
    store = _stub_web_api()
    c = _authed()
    for text, due in (("banana", ""), ("Cherry", "2026-12-20"), ("apple", "2026-12-28")):
        c.post("/add", data={"owner": "josh", "text": text, "due_date": due})
    def order(query=""):
        html = c.get("/" + query).get_data(as_text=True)
        return sorted(("banana", "Cherry", "apple"), key=lambda t: html.index(f'col-text">{t}<'))
    check("default is added order", order() == ["banana", "Cherry", "apple"])
    check("by due, undated last", order("?sort=due") == ["Cherry", "apple", "banana"])
    check("by due descending, undated still last", order("?sort=due&dir=desc") == ["apple", "Cherry", "banana"])
    check("by task, ignoring case", order("?sort=text") == ["apple", "banana", "Cherry"])
    check("choice is remembered", order() == ["apple", "banana", "Cherry"])
    check("unknown column ignored", order("?sort=nope") == ["apple", "banana", "Cherry"])
    check("overdue marked once", c.get("/").get_data(as_text=True).count("col-due overdue") == 1)
    row = store["rows"][1]
    c.post("/edit", data={"id": row["id"], "text": "Cherry", "added_date": "2026-11-01", "due_date": ""})
    check("edit sets added and clears due", (row["added_date"], row["due_date"]) == ("2026-11-01", None))
    n = len(store["rows"])
    c.post("/add", data={"owner": "josh", "text": "bad", "due_date": "soon"})
    check("bad due date adds nothing", len(store["rows"]) == n)
    c.post("/add", data={"owner": "josh", "text": "don't"})
    check("delete confirm survives an apostrophe",
          "don\\u0027t" in c.get("/").get_data(as_text=True))


def _find_row(store, tid):
    return next((r for r in store["rows"] if r["id"] == int(tid)), None)


def _raises(fn):
    try:
        fn(); return False
    except Exception:
        return True


if __name__ == "__main__":
    for _t in (
        test_auth, test_rate_limit, test_client_ip_source,
        test_db_crud, test_db_purge, test_digest_snapshot,
        test_api_key_required, test_api_crud,
        test_digest_disabled_logs_no_send, test_digest_enabled_sends,
        test_reply_dormant_noop, test_reply_enabled_completes, test_reply_owner_mismatch,
        test_reply_numbers_stay_stable, test_reply_ignores_prose,
        test_digest_one_failure_does_not_block_others,
        test_calls_do_not_share_a_room,
        test_migration, test_dates, test_due_date_in_sms,
        test_web_routes, test_web_dates_and_sort,
    ):
        try:
            _t()
        except AssertionError:
            print(f"  ...{_t.__name__} aborted at first failed check")
    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
