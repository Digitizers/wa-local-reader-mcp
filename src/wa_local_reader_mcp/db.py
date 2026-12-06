"""Read-only queries against WhatsApp's ChatStorage.sqlite.

The database belongs to the running WhatsApp app and is in WAL mode. We open it
with ``mode=ro`` and ``PRAGMA query_only`` so nothing here can write to it, and
we never use ``immutable=1`` (that skips the WAL and can return stale or torn
data while WhatsApp is writing).

One connection is kept for the life of the process: on macOS every open of a
file inside another app's group container goes through an app-data protection
check that takes seconds, and SQLite opens three files. The connection runs in
autocommit mode and every query is fetched completely, so no read transaction
stays open between calls and WhatsApp's checkpoints are never held back.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import urllib.parse
from datetime import datetime
from pathlib import Path

APPLE_EPOCH = 978307200  # 2001-01-01T00:00:00Z in Unix seconds

DEFAULT_CONTAINER = Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"

MAX_CHATS = 25
MAX_MESSAGES = 50

MESSAGE_TYPES = {
    0: "text",
    1: "image",
    2: "video",
    3: "audio",
    4: "contact",
    5: "location",
    6: "system",
    7: "link",
    8: "document",
    10: "call",
    11: "gif",
    14: "deleted",
    15: "sticker",
}


class WhatsAppError(Exception):
    """A request that cannot be answered; the message is safe to show the caller."""


def container_path() -> Path:
    return Path(os.environ.get("WA_LOCAL_READER_CONTAINER", str(DEFAULT_CONTAINER))).expanduser()


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


_DIGIT_QUERY = re.compile(r"^\+?[\d\s-]+$")


def _digits_only(text: str | None) -> str | None:
    """ASCII digits of ``text``; drops bidi marks, non-breaking hyphens and spaces."""
    if text is None:
        return None
    return "".join(ch for ch in text if "0" <= ch <= "9")


def _to_local_iso(apple_seconds: float | None) -> str | None:
    if apple_seconds is None:
        return None
    return datetime.fromtimestamp(apple_seconds + APPLE_EPOCH).isoformat(timespec="seconds")


def _to_apple_seconds(iso: str) -> float:
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise WhatsAppError(f"Not an ISO date/time: {iso!r}") from exc
    # A naive value is read as local time, like the dates this module returns.
    return moment.timestamp() - APPLE_EPOCH


def _chat_kind(jid: str | None) -> str:
    if not jid:
        return "unknown"
    if jid.endswith("@g.us"):
        return "group"
    if jid.endswith(("@status", ".status")) or "status@" in jid:
        return "status"
    if jid.endswith("@newsletter"):
        return "channel"
    return "person"


# The database layout is not documented by WhatsApp and may change with an app update.
REQUIRED_SCHEMA = {
    "ZWACHATSESSION": {"Z_PK", "ZPARTNERNAME", "ZCONTACTJID", "ZLASTMESSAGEDATE"},
    "ZWAMESSAGE": {"Z_PK", "ZCHATSESSION", "ZMESSAGEDATE", "ZISFROMME", "ZMESSAGETYPE", "ZTEXT",
                   "ZGROUPMEMBER"},
    "ZWAMEDIAITEM": {"Z_PK", "ZMESSAGE", "ZMOVIEDURATION", "ZTITLE", "ZMEDIALOCALPATH"},
    "ZWAGROUPMEMBER": {"Z_PK", "ZCONTACTNAME", "ZFIRSTNAME", "ZMEMBERJID"},
}


def _check_schema(conn: sqlite3.Connection) -> None:
    missing = []
    for table, columns in REQUIRED_SCHEMA.items():
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not present:
            missing.append(table)
        else:
            missing += [f"{table}.{col}" for col in sorted(columns - present)]
    if missing:
        raise WhatsAppError(
            "The WhatsApp database layout has changed and this version cannot read it safely "
            f"(missing: {', '.join(missing)}). Please open an issue with your WhatsApp version."
        )


class WhatsAppDB:
    def __init__(self, container: Path | None = None) -> None:
        self.container = (container or container_path()).expanduser()
        self.db_path = self.container / "ChatStorage.sqlite"
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    # -- connection ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path.is_file():
            raise WhatsAppError(f"WhatsApp database not found at {self.db_path}")
        uri = "file:" + urllib.parse.quote(str(self.db_path)) + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA query_only = 1")
        conn.create_function("wa_digits", 1, _digits_only, deterministic=True)
        try:
            _check_schema(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            for attempt in (1, 2):
                if self._conn is None:
                    self._conn = self._connect()
                try:
                    cursor = self._conn.execute(sql, params)
                    try:
                        return cursor.fetchall()
                    finally:
                        cursor.close()
                except sqlite3.DatabaseError:
                    # WhatsApp may have replaced the file or the handle went stale: reopen once.
                    self._conn.close()
                    self._conn = None
                    if attempt == 2:
                        raise
        raise AssertionError("unreachable")

    # -- queries ------------------------------------------------------------

    def find_chats(self, query: str, limit: int = 10) -> list[dict]:
        query = query.strip()
        if not query:
            raise WhatsAppError("Give part of a chat name or phone number.")
        limit = max(1, min(int(limit), MAX_CHATS))
        pattern = _like_pattern(query)
        # Phone-like queries also match on digits alone: LID chats keep the number only in the
        # name, formatted with bidi marks and U+2011 hyphens, so a plain substring match misses it.
        digits = _digits_only(query) if _DIGIT_QUERY.match(query) else ""
        rows = self._query(
            """
            SELECT Z_PK, ZPARTNERNAME, ZCONTACTJID, ZLASTMESSAGEDATE
            FROM ZWACHATSESSION
            WHERE ZPARTNERNAME LIKE ? ESCAPE '\\' OR ZCONTACTJID LIKE ? ESCAPE '\\'
               OR (? != '' AND (instr(wa_digits(ZPARTNERNAME), ?) > 0
                                OR instr(wa_digits(ZCONTACTJID), ?) > 0))
            ORDER BY ZLASTMESSAGEDATE DESC
            LIMIT ?
            """,
            (pattern, pattern, digits, digits, digits, limit),
        )
        return [
            {
                "chat_id": pk,
                "name": name,
                "jid": jid,
                "kind": _chat_kind(jid),
                "last_message_at": _to_local_iso(last),
            }
            for pk, name, jid, last in rows
        ]

    def chat_name(self, chat_id: int) -> str | None:
        rows = self._query("SELECT ZPARTNERNAME FROM ZWACHATSESSION WHERE Z_PK = ?", (int(chat_id),))
        if not rows:
            raise WhatsAppError(f"No chat with id {chat_id}. Use find_chats first.")
        return rows[0][0]

    def read_chat(
        self,
        chat_id: int,
        limit: int = 20,
        before: str | None = None,
        before_message_id: int | None = None,
    ) -> dict:
        """Newest messages first in the query, returned oldest first.

        Paging: pass the returned ``next_before_message_id`` as ``before_message_id``. The cursor uses
        (timestamp, message id), so messages that share a timestamp are never skipped. ``before`` (an
        ISO date/time) only jumps to a point in time.
        """
        name = self.chat_name(chat_id)
        limit = max(1, min(int(limit), MAX_MESSAGES))
        params: list = [int(chat_id)]
        before_clause = ""
        if before_message_id is not None:
            anchor = self._query(
                "SELECT ZMESSAGEDATE FROM ZWAMESSAGE WHERE Z_PK = ? AND ZCHATSESSION = ?",
                (int(before_message_id), int(chat_id)),
            )
            if not anchor:
                raise WhatsAppError(f"Message {before_message_id} is not in chat {chat_id}.")
            before_clause += " AND (m.ZMESSAGEDATE < ? OR (m.ZMESSAGEDATE = ? AND m.Z_PK < ?))"
            params += [anchor[0][0], anchor[0][0], int(before_message_id)]
        if before:
            before_clause += " AND m.ZMESSAGEDATE < ?"
            params.append(_to_apple_seconds(before))
        params.append(limit)
        rows = self._query(
            f"""
            SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, m.ZMESSAGETYPE, m.ZTEXT,
                   COALESCE(g.ZCONTACTNAME, g.ZFIRSTNAME, g.ZMEMBERJID),
                   i.ZMOVIEDURATION, i.ZTITLE, i.ZMEDIALOCALPATH
            FROM ZWAMESSAGE m
            LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER
            LEFT JOIN ZWAMEDIAITEM i ON i.ZMESSAGE = m.Z_PK
            WHERE m.ZCHATSESSION = ? {before_clause}
            ORDER BY m.ZMESSAGEDATE DESC, m.Z_PK DESC
            LIMIT ?
            """,
            tuple(params),
        )
        messages = []
        for pk, date, from_me, mtype, text, sender, duration, title, local_path in reversed(rows):
            message = {
                "message_id": pk,
                "at": _to_local_iso(date),
                "from_me": bool(from_me),
                "type": MESSAGE_TYPES.get(mtype, f"type {mtype}"),
                "text": text,
            }
            if sender and not from_me:
                message["sender"] = sender
            if mtype in (1, 2, 3, 8, 11, 15):
                message["media"] = {
                    "duration_seconds": duration or None,
                    "title": title,
                    "downloaded": bool(local_path),
                }
            messages.append(message)
        has_more = len(rows) == limit
        return {
            "chat_id": int(chat_id),
            "name": name,
            "messages": messages,
            "has_more": has_more,
            "next_before_message_id": messages[0]["message_id"] if has_more and messages else None,
        }

    def voice_note_path(self, message_id: int) -> tuple[Path, int, str | None]:
        """Return (file path, chat id, chat name) for an audio message, inside the container only."""
        rows = self._query(
            """
            SELECT m.ZMESSAGETYPE, m.ZCHATSESSION, s.ZPARTNERNAME, i.ZMEDIALOCALPATH
            FROM ZWAMESSAGE m
            LEFT JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION
            LEFT JOIN ZWAMEDIAITEM i ON i.ZMESSAGE = m.Z_PK
            WHERE m.Z_PK = ?
            """,
            (int(message_id),),
        )
        if not rows:
            raise WhatsAppError(f"No message with id {message_id}.")
        mtype, chat_id, chat_name, rel = rows[0]
        if mtype != 3:
            raise WhatsAppError(f"Message {message_id} is not a voice note or audio message.")
        if not rel:
            raise WhatsAppError(
                "The audio file is not on this Mac yet. Open the chat in the WhatsApp Mac app "
                "and play the note once, then try again."
            )
        root = self.container.resolve()
        for candidate in (self.container / "Message" / rel, self.container / rel):
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root):
                raise WhatsAppError("Refusing a media path outside the WhatsApp folder.")
            if resolved.is_file():
                return resolved, chat_id, chat_name
        raise WhatsAppError(
            "The audio file is recorded but missing on disk. Play it once in the WhatsApp Mac app."
        )
