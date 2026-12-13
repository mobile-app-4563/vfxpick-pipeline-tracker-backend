"""Real-time collaboration endpoints for the spreadsheet grids.

* ``GET  /api/collab/history``  — cell-level change history (audit trail).
* ``WS   /api/collab/presence`` — live presence + cell locking.

WebSocket protocol (JSON text frames)::

    client -> server
      {"type": "join",  "grid": "production"}
      {"type": "focus", "rowId": "GRID12", "field": "status"}   # rowId null = none
      {"type": "lock",  "rowId": "GRID12", "field": "status", "requestId": "7"}
      {"type": "unlock"}
      {"type": "ping"}                                          # every ~15 s

    server -> client
      {"type": "welcome",     "self": {...user...}}
      {"type": "presence",    "grid": "...", "users": [{connId, userId, name,
                               color, rowId, field, editing}, ...]}
      {"type": "lock_result", "requestId": "7", "granted": true|false,
                               "holder": {...user...}}
      {"type": "row_updated", "grid": "...", "rowId": "...", "row": {...},
                               "by": {"userId": "...", "name": "..."}}
      {"type": "rows_changed","grid": "...", "by": {...}}
      {"type": "pong"}

Browsers cannot set headers on a WebSocket, so the JWT travels in the
``token`` query parameter and is checked exactly like ``token_required``.
"""

import json
import logging
import os

import jwt
from flask import Blueprint, request

from auth.middleware import token_required
from collab.presence import hub
from common.cell_history import GRID_PRODUCTION, GRID_PROJECTS, fetch_cell_history
from common.db_utils import get_user
from common.http import failure, success

log = logging.getLogger(__name__)

collab_bp = Blueprint("collab", __name__)

_GRIDS = {GRID_PRODUCTION, GRID_PROJECTS}
# Seconds the socket waits for a frame before checking the connection.
_RECEIVE_TIMEOUT = 60


@collab_bp.route("/history", methods=["GET"])
@token_required
def cell_history(current_user_id):
    """Change history, newest first.

    Query params: grid (required), rowId, field, limit (default 200).
    """
    grid = (request.args.get("grid") or "").strip()
    if grid not in _GRIDS:
        return failure("grid must be one of: " + ", ".join(sorted(_GRIDS)), 400)
    if not get_user(current_user_id):
        return failure("Access denied", 403)
    try:
        entries = fetch_cell_history(
            grid,
            row_id=(request.args.get("rowId") or "").strip() or None,
            field=(request.args.get("field") or "").strip() or None,
            limit=request.args.get("limit", type=int, default=200),
        )
    except Exception as e:
        return failure(f"Failed to load change history: {e}", 500)
    return success({"history": entries})


@collab_bp.route("/presence/users", methods=["GET"])
@token_required
def presence_users(current_user_id):
    """Who is on a grid right now (debugging / non-socket clients)."""
    grid = (request.args.get("grid") or "").strip()
    if grid not in _GRIDS:
        return failure("Unknown grid", 400)
    return success({"users": hub.users_on(grid)})


def _user_from_token(token):
    if not token:
        return None
    try:
        payload = jwt.decode(token, os.getenv("SECRET_KEY"), algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None
    user = get_user(payload.get("user_id"))
    if not user or user.get("status") == "Disabled":
        return None
    return user


def _handle_message(conn, message):
    kind = message.get("type")
    if kind == "ping":
        hub.heartbeat(conn)
        conn.send({"type": "pong"})
    elif kind == "focus":
        hub.focus(conn, message.get("rowId"), message.get("field"))
    elif kind == "lock":
        row_id, field = message.get("rowId"), message.get("field")
        if not row_id or not field:
            conn.send({"type": "lock_result", "requestId": message.get("requestId"), "granted": False})
            return
        granted, holder = hub.try_lock(conn, row_id, field)
        conn.send(
            {
                "type": "lock_result",
                "requestId": message.get("requestId"),
                "granted": granted,
                "holder": holder,
            }
        )
    elif kind == "unlock":
        hub.unlock(conn)
    elif kind == "join":
        grid = message.get("grid")
        if grid in _GRIDS:
            hub.switch_grid(conn, grid)


def init_presence_socket(app):
    """Register the WebSocket route. Needs the ``flask-sock`` package; when it
    is missing the API still runs and the grids simply show no presence."""
    try:
        from flask_sock import Sock
    except ImportError:
        log.warning(
            "flask-sock is not installed - live presence is disabled. "
            "Run: pip install -r requirements.txt"
        )
        return

    sock = Sock(app)

    @sock.route("/api/collab/presence")
    def presence_socket(ws):
        user = _user_from_token(request.args.get("token"))
        if user is None:
            ws.send(json.dumps({"type": "error", "error": "unauthorized"}))
            ws.close(reason=1008, message="unauthorized")
            return
        grid = request.args.get("grid")
        if grid not in _GRIDS:
            grid = GRID_PRODUCTION
        conn = hub.connect(ws, user, grid)
        try:
            while conn.alive:
                raw = ws.receive(timeout=_RECEIVE_TIMEOUT)
                if raw is None:
                    # Nothing for a minute: the client pings every 15 s, so
                    # it is gone (tab asleep, network dropped).
                    break
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(message, dict):
                    _handle_message(conn, message)
        except Exception as exc:  # ConnectionClosed and friends
            log.debug("Presence socket closed: %s", exc)
        finally:
            hub.disconnect(conn)
