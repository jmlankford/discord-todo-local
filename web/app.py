"""
TaskBot v2 — Web UI
===================
The primary interface. Lists tasks grouped by user (Josh / JB / Zach) and lets
any viewer manage anyone's list: add for any user, edit text, owner and dates,
complete, and soft-delete. Lists sort by any column (added date by default). An admin purge hard-deletes long-soft-deleted rows.

The SQLite DB is the single source of truth. This UI never touches the DB file
directly — all CRUD goes through the server's internal API (see api_client.py),
so the server stays the single writer. Shared-password auth (auth.py) is
unchanged from the Discord-era UI.
"""

import os
from datetime import date

from flask import (
    Flask, flash, redirect, render_template, request, session, url_for
)
from werkzeug.middleware.proxy_fix import ProxyFix

import config
import auth
import api_client as api
from dates import is_overdue, parse_date, short_date

app = Flask(__name__)

app.secret_key = os.environ.get("SESSION_SECRET") or os.urandom(32).hex()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=64 * 1024,
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# Canonical owners + display names for the template.
OWNERS = list(config.OWNERS)                       # ["josh","jb","zach"]
DISPLAY = dict(config.USERNAME_BY_OWNER)           # {"josh":"Josh",...}


# ── Auth gate ─────────────────────────────────────────────────────────────────
@app.before_request
def require_login():
    if request.endpoint in {"login", "health", "static"}:
        return None
    if not auth.is_authed():
        return redirect(url_for("login"))
    return None


@app.route("/login", methods=["GET", "POST"])
def login():
    if auth.is_authed():
        return redirect(url_for("index"))
    if request.method == "POST":
        locked = auth.lockout_remaining()
        if locked > 0:
            return render_template(
                "login.html",
                error=f"Too many attempts. Try again in {locked // 60 + 1} min.",
            ), 429
        if auth.check_password(request.form.get("password", "")):
            auth.record_success()
            session.clear()
            session["authed"] = True
            return redirect(url_for("index"))
        locked = auth.record_failure()
        msg = "Incorrect password." if not locked else f"Too many attempts. Locked for {locked // 60} min."
        return render_template("login.html", error=msg), 401
    return render_template("login.html", error=None)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ── Sorting ───────────────────────────────────────────────────────────────────
SORT_COLUMNS = {"text": "Task", "added": "Added", "due": "Due"}


def _current_sort():
    """(column, direction). Remembered in the session so it survives add/edit/etc."""
    if request.args.get("sort") in SORT_COLUMNS:
        session["sort"] = request.args["sort"]
        session["dir"] = "desc" if request.args.get("dir") == "desc" else "asc"
    return session.get("sort", "added"), session.get("dir", "asc")


def _sort_tasks(tasks, column, direction):
    """Input arrives in added order, which breaks ties. No due date sorts last."""
    reverse = direction == "desc"
    if column == "text":
        return sorted(tasks, key=lambda t: t["text"].casefold(), reverse=reverse)
    if column == "due":
        dated = [t for t in tasks if t.get("due_date")]
        undated = [t for t in tasks if not t.get("due_date")]
        return sorted(dated, key=lambda t: t["due_date"], reverse=reverse) + undated
    return tasks[::-1] if reverse else tasks


# ── Main page ─────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    try:
        data = api.list_tasks(status="open")
    except Exception as e:
        return render_template("index.html", groups=None, load_error=str(e),
                               owners=OWNERS, display=DISPLAY), 502
    today = data.get("today") or date.today().isoformat()
    column, direction = _current_sort()
    groups = {o: _sort_tasks(tasks, column, direction)
              for o, tasks in data.get("groups", {}).items()}
    return render_template("index.html", groups=groups, today=today,
                           columns=SORT_COLUMNS, sort=column, direction=direction,
                           short_date=short_date, is_overdue=is_overdue,
                           counts=data.get("counts", {}), load_error=None,
                           owners=OWNERS, display=DISPLAY)


# ── Mutations ─────────────────────────────────────────────────────────────────
@app.route("/add", methods=["POST"])
def add_task():
    owner = config.owner_of(request.form.get("owner", ""))
    text = (request.form.get("text", "") or "").strip()
    due = request.form.get("due_date", "").strip()
    if not owner:
        flash("Unknown user.", "error")
    elif not text:
        flash("Task text is empty.", "error")
    else:
        try:
            api.add_task(owner, text, due_date=parse_date(due, "due date") if due else None)
            flash(f"Added to {DISPLAY[owner]}: “{text}”", "ok")
        except Exception as e:
            flash(f"Could not add task: {e}", "error")
    return redirect(url_for("index"))


@app.route("/edit", methods=["POST"])
def edit_task():
    task_id = request.form.get("id", "")
    text = (request.form.get("text", "") or "").strip()
    new_owner = config.owner_of(request.form.get("owner", ""))
    if not task_id.isdigit():
        flash("Bad task id.", "error")
        return redirect(url_for("index"))
    if not text:
        flash("Task text is empty.", "error")
        return redirect(url_for("index"))
    try:
        # A field missing from the form (a tab opened before an upgrade) stays
        # unchanged; a due date submitted empty is cleared.
        api.edit_task(task_id, text=text, owner=new_owner or None,
                      added_date=request.form.get("added_date") or None,
                      due_date=request.form.get("due_date"))
        flash("Task updated.", "ok")
    except Exception as e:
        flash(f"Could not update task: {e}", "error")
    return redirect(url_for("index"))


@app.route("/complete", methods=["POST"])
def complete_task():
    task_id = request.form.get("id", "")
    if not task_id.isdigit():
        flash("Bad task id.", "error")
        return redirect(url_for("index"))
    try:
        res = api.complete_task(task_id)
        flash("Marked complete." if res.get("ok") else "Task was not open.", "ok" if res.get("ok") else "error")
    except Exception as e:
        flash(f"Could not complete task: {e}", "error")
    return redirect(url_for("index"))


@app.route("/delete", methods=["POST"])
def delete_task():
    task_id = request.form.get("id", "")
    if not task_id.isdigit():
        flash("Bad task id.", "error")
        return redirect(url_for("index"))
    try:
        res = api.delete_task(task_id)
        flash("Deleted." if res.get("ok") else "Task not found.", "ok" if res.get("ok") else "error")
    except Exception as e:
        flash(f"Could not delete task: {e}", "error")
    return redirect(url_for("index"))


@app.route("/purge", methods=["POST"])
def purge():
    try:
        res = api.purge(days=30)
        flash(f"Purged {res.get('purged', 0)} task(s) deleted over 30 days ago.", "ok")
    except Exception as e:
        flash(f"Purge failed: {e}", "error")
    return redirect(url_for("index"))


# ── Health (no auth) ──────────────────────────────────────────────────────────
@app.route("/health")
def health():
    return {"status": "ok"}, 200


if __name__ == "__main__":
    from waitress import serve
    port = int(os.environ.get("PORT", "8080"))
    serve(app, host="0.0.0.0", port=port)
