"""
TaskBot v2 — internal CRUD API (the web UI is the client).

The server is the single DB writer; the web container calls these endpoints over
the compose network. Every route requires the shared INTERNAL_API_KEY in the
X-Internal-Key header and FAILS CLOSED if the key is unset — these paths live on
the same app as the public Twilio webhooks (switchboard.thebloomandrose.com), so
they must not be open.

Routes (all POST unless noted), JSON responses:
  GET  /api/tasks?status=open|done|deleted|all   -> {"groups": {owner: [task...]}, "counts": {...}}
  POST /api/tasks            {owner, text, source?, created_by?} -> {"id": n}
  POST /api/tasks/<id>/edit  {text?, owner?}                     -> {"ok": bool}
  POST /api/tasks/<id>/complete                                  -> {"ok": bool}
  POST /api/tasks/<id>/delete                                    -> {"ok": bool}  (soft)
  POST /api/tasks/purge      {days?}                             -> {"purged": n}
"""

import hmac
import logging
from functools import wraps

from flask import Blueprint, jsonify, request

import config
import db

log = logging.getLogger("taskbot.api")

bp = Blueprint("tasks_api", __name__, url_prefix="/api")


def require_key(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        provided = request.headers.get("X-Internal-Key", "")
        expected = config.INTERNAL_API_KEY
        if not expected or not hmac.compare_digest(provided, expected):
            return jsonify({"error": "unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapped


def _payload() -> dict:
    """Accept JSON or form-encoded bodies interchangeably."""
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


@bp.get("/tasks")
@require_key
def list_tasks():
    status = request.args.get("status", "open")
    if status not in ("open", "done", "deleted", "all"):
        return jsonify({"error": "bad status"}), 400
    groups = db.list_grouped(status=status)
    counts = {o: len(v) for o, v in groups.items()}
    return jsonify({"groups": groups, "counts": counts}), 200


@bp.post("/tasks")
@require_key
def create_task():
    p = _payload()
    try:
        task_id = db.add_task(
            owner=p.get("owner", ""),
            text=p.get("text", ""),
            source=p.get("source", "web"),
            created_by=p.get("created_by"),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"id": task_id}), 201


@bp.post("/tasks/<int:task_id>/edit")
@require_key
def edit_task(task_id):
    p = _payload()
    text = p.get("text")
    owner = p.get("owner")
    if text is None and owner is None:
        return jsonify({"error": "nothing to update"}), 400
    try:
        ok = db.edit_task(task_id, text=text, owner=owner)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": ok}), (200 if ok else 404)


@bp.post("/tasks/<int:task_id>/complete")
@require_key
def complete_task(task_id):
    ok = db.complete_task(task_id)
    return jsonify({"ok": ok}), (200 if ok else 404)


@bp.post("/tasks/<int:task_id>/delete")
@require_key
def delete_task(task_id):
    ok = db.soft_delete_task(task_id)
    return jsonify({"ok": ok}), (200 if ok else 404)


@bp.post("/tasks/purge")
@require_key
def purge():
    p = _payload()
    try:
        days = int(p.get("days", 30))
    except (TypeError, ValueError):
        days = 30
    n = db.purge_deleted(older_than_days=days)
    log.info("[api] purged %d soft-deleted task(s) older than %d days", n, days)
    return jsonify({"purged": n}), 200
