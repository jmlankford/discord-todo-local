"""
Thin HTTP client the web UI uses to reach the server's CRUD API.

The server owns the DB (single writer); the web container never opens the DB
file. Calls go over the compose network to TASKBOT_API_URL with the shared
INTERNAL_API_KEY header.
"""

import requests

import config

_TIMEOUT = 10


class ApiError(Exception):
    pass


def _headers():
    return {"X-Internal-Key": config.INTERNAL_API_KEY}


def _url(path):
    return f"{config.TASKBOT_API_URL}{path}"


def _check(r):
    if r.status_code // 100 != 2:
        msg = ""
        try:
            msg = r.json().get("error", "")
        except Exception:
            msg = r.text[:200]
        raise ApiError(msg or f"server returned {r.status_code}")
    return r.json() if r.content else {}


def list_tasks(status="open"):
    r = requests.get(_url("/api/tasks"), params={"status": status},
                     headers=_headers(), timeout=_TIMEOUT)
    return _check(r)


def add_task(owner, text, due_date=None):
    r = requests.post(_url("/api/tasks"),
                      json={"owner": owner, "text": text, "due_date": due_date, "source": "web"},
                      headers=_headers(), timeout=_TIMEOUT)
    return _check(r)


def edit_task(task_id, text=None, owner=None, added_date=None, due_date=None):
    """None leaves a field unchanged; due_date="" clears the due date."""
    payload = {}
    if text is not None:
        payload["text"] = text
    if owner is not None:
        payload["owner"] = owner
    if added_date is not None:
        payload["added_date"] = added_date
    if due_date is not None:
        payload["due_date"] = due_date
    r = requests.post(_url(f"/api/tasks/{int(task_id)}/edit"),
                      json=payload, headers=_headers(), timeout=_TIMEOUT)
    return _check(r)


def complete_task(task_id):
    r = requests.post(_url(f"/api/tasks/{int(task_id)}/complete"),
                      headers=_headers(), timeout=_TIMEOUT)
    return _check(r)


def delete_task(task_id):
    r = requests.post(_url(f"/api/tasks/{int(task_id)}/delete"),
                      headers=_headers(), timeout=_TIMEOUT)
    return _check(r)


def purge(days=30):
    r = requests.post(_url("/api/tasks/purge"), json={"days": days},
                      headers=_headers(), timeout=_TIMEOUT)
    return _check(r)
