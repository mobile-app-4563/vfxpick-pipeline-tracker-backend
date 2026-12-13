"""Live presence and cell locking for the spreadsheet grids.

One :class:`PresenceHub` lives in the Flask process. Every browser tab on a
grid holds a WebSocket (see collab/routes.py) and is one *connection* here.
The hub tracks, per grid:

* who is connected, and the cell each user has focused (drawn as a coloured
  outline on everyone else's grid);
* cell locks: a user who starts editing a cell locks it, so nobody else can
  open an editor on that cell until the first user commits, cancels or
  disconnects. Locks expire after ``LOCK_TTL_SECONDS`` without a heartbeat,
  so a crashed tab can never hold a cell forever.

Routes that save grid data call :func:`hub.broadcast_row` so every other open
grid updates the row in place, and :func:`hub.lock_holder` to refuse a save
into a cell someone else is editing.

The hub is in-memory: run the API as ONE process (the Flask dev server or a
single threaded worker). With several worker processes each one would hold
its own hub and users on different workers would not see each other.
"""

import json
import logging
import threading
import time
import uuid

log = logging.getLogger(__name__)

LOCK_TTL_SECONDS = 45
# Colours handed to users for their outline/avatar (stable per user id).
_PALETTE = [
    "#F97316",  # orange
    "#A855F7",  # purple
    "#06B6D4",  # cyan
    "#EC4899",  # pink
    "#EAB308",  # yellow
    "#3B82F6",  # blue
    "#14B8A6",  # teal
    "#F43F5E",  # rose
    "#84CC16",  # lime
    "#8B5CF6",  # violet
]


def color_for(user_id):
    digest = sum((i + 1) * ord(ch) for i, ch in enumerate(str(user_id)))
    return _PALETTE[digest % len(_PALETTE)]


class _Connection:
    def __init__(self, ws, user_id, name, role, grid):
        self.conn_id = uuid.uuid4().hex[:12]
        self.ws = ws
        self.user_id = str(user_id)
        self.name = name or str(user_id)
        self.role = role or ""
        self.grid = grid
        self.color = color_for(user_id)
        self.row_id = None
        self.field = None
        self.editing = False
        self.send_lock = threading.Lock()
        self.alive = True

    def public(self):
        return {
            "connId": self.conn_id,
            "userId": self.user_id,
            "name": self.name,
            "role": self.role,
            "color": self.color,
            "rowId": self.row_id,
            "field": self.field,
            "editing": self.editing,
        }

    def send(self, payload):
        if not self.alive:
            return False
        try:
            text = json.dumps(payload, default=str)
            # simple-websocket sockets are not safe for concurrent writers.
            with self.send_lock:
                self.ws.send(text)
            return True
        except Exception:
            self.alive = False
            return False


class PresenceHub:
    def __init__(self):
        self._lock = threading.RLock()
        self._connections = {}  # conn_id -> _Connection
        # (grid, row_id, field) -> (conn_id, expires_at)
        self._locks = {}

    # ── connections ──────────────────────────────────────────────────────
    def connect(self, ws, user, grid):
        conn = _Connection(
            ws,
            user.get("user_id"),
            user.get("name"),
            user.get("role"),
            grid,
        )
        with self._lock:
            self._connections[conn.conn_id] = conn
        conn.send({"type": "welcome", "self": conn.public()})
        self._broadcast_presence(grid)
        return conn

    def disconnect(self, conn):
        with self._lock:
            self._connections.pop(conn.conn_id, None)
            self._release_locks_locked(conn.conn_id)
        conn.alive = False
        self._broadcast_presence(conn.grid)

    def switch_grid(self, conn, grid):
        if not grid or grid == conn.grid:
            return
        old = conn.grid
        with self._lock:
            self._release_locks_locked(conn.conn_id)
            conn.grid = grid
            conn.row_id = conn.field = None
            conn.editing = False
        self._broadcast_presence(old)
        self._broadcast_presence(grid)

    # ── focus & locks ────────────────────────────────────────────────────
    def focus(self, conn, row_id, field):
        with self._lock:
            conn.row_id = str(row_id) if row_id else None
            conn.field = field or None
            if not conn.row_id:
                conn.editing = False
                self._release_locks_locked(conn.conn_id)
        self._broadcast_presence(conn.grid)

    def try_lock(self, conn, row_id, field):
        """Lock (grid,row,field) for [conn]. Returns (granted, holder_dict)."""
        key = (conn.grid, str(row_id), field)
        now = time.monotonic()
        with self._lock:
            held = self._locks.get(key)
            if held:
                holder = self._connections.get(held[0])
                still_valid = holder is not None and holder.alive and held[1] > now
                if still_valid and holder.user_id != conn.user_id:
                    return False, holder.public()
            # One editor per connection: drop any other lock it holds.
            self._release_locks_locked(conn.conn_id)
            self._locks[key] = (conn.conn_id, now + LOCK_TTL_SECONDS)
            conn.row_id = str(row_id)
            conn.field = field
            conn.editing = True
        self._broadcast_presence(conn.grid)
        return True, conn.public()

    def unlock(self, conn):
        with self._lock:
            self._release_locks_locked(conn.conn_id)
            conn.editing = False
        self._broadcast_presence(conn.grid)

    def heartbeat(self, conn):
        expires = time.monotonic() + LOCK_TTL_SECONDS
        with self._lock:
            for key, (conn_id, _exp) in list(self._locks.items()):
                if conn_id == conn.conn_id:
                    self._locks[key] = (conn_id, expires)

    def lock_holder(self, grid, row_id, field):
        """The user holding a live lock on the cell, or None."""
        key = (grid, str(row_id), field)
        now = time.monotonic()
        with self._lock:
            held = self._locks.get(key)
            if not held:
                return None
            holder = self._connections.get(held[0])
            if holder is None or not holder.alive or held[1] <= now:
                self._locks.pop(key, None)
                return None
            return {"userId": holder.user_id, "name": holder.name}

    def blocked_by_other(self, grid, row_id, field, user_id):
        """Name of another user editing the cell, or None when it is free."""
        holder = self.lock_holder(grid, row_id, field)
        if holder and holder["userId"] != str(user_id):
            return holder["name"]
        return None

    def _release_locks_locked(self, conn_id):
        for key, (owner, _exp) in list(self._locks.items()):
            if owner == conn_id:
                self._locks.pop(key, None)

    # ── broadcasting ─────────────────────────────────────────────────────
    def users_on(self, grid):
        with self._lock:
            return [c.public() for c in self._connections.values() if c.grid == grid and c.alive]

    def _targets(self, grid, exclude_user_id=None):
        with self._lock:
            return [
                c
                for c in self._connections.values()
                if c.grid == grid and c.alive and (exclude_user_id is None or c.user_id != str(exclude_user_id))
            ]

    def _broadcast_presence(self, grid):
        if not grid:
            return
        payload = {"type": "presence", "grid": grid, "users": self.users_on(grid)}
        self._send_all(self._targets(grid), payload)

    def broadcast_row(self, grid, row_id, row, by_user=None):
        """Tell every other open grid that [row_id] now holds [row]."""
        by_user = by_user or {}
        payload = {
            "type": "row_updated",
            "grid": grid,
            "rowId": str(row_id),
            "row": row,
            "by": {"userId": str(by_user.get("user_id") or ""), "name": by_user.get("name")},
        }
        self._send_all(self._targets(grid, exclude_user_id=by_user.get("user_id")), payload)

    def broadcast_rows_changed(self, grid, by_user=None):
        """Rows were added/removed in bulk — other grids should reload."""
        by_user = by_user or {}
        payload = {
            "type": "rows_changed",
            "grid": grid,
            "by": {"userId": str(by_user.get("user_id") or ""), "name": by_user.get("name")},
        }
        self._send_all(self._targets(grid, exclude_user_id=by_user.get("user_id")), payload)

    def _send_all(self, targets, payload):
        dead = [c for c in targets if not c.send(payload)]
        if dead:
            with self._lock:
                for c in dead:
                    self._connections.pop(c.conn_id, None)
                    self._release_locks_locked(c.conn_id)


hub = PresenceHub()


def safe_broadcast_row(grid, row_id, row, by_user=None):
    """broadcast_row that can never break the request that saved the row."""
    try:
        hub.broadcast_row(grid, row_id, row, by_user)
    except Exception:  # pragma: no cover
        log.exception("Presence broadcast failed for %s/%s", grid, row_id)


def safe_broadcast_rows_changed(grid, by_user=None):
    try:
        hub.broadcast_rows_changed(grid, by_user)
    except Exception:  # pragma: no cover
        log.exception("Presence broadcast failed for %s", grid)
