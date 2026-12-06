"""A small fake WhatsApp container: same tables and columns the server reads, WAL mode."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from wa_local_reader_mcp.db import APPLE_EPOCH, WhatsAppDB


def apple(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp() - APPLE_EPOCH


@pytest.fixture
def container(tmp_path: Path) -> Path:
    root = tmp_path / "group.net.whatsapp.WhatsApp.shared"
    (root / "Message/Media/111@lid/a/b").mkdir(parents=True)
    (root / "Message/Media/111@lid/a/b/voice.opus").write_bytes(b"fake-opus")
    conn = sqlite3.connect(root / "ChatStorage.sqlite")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(
        """
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZPARTNERNAME TEXT, ZCONTACTJID TEXT,
                                     ZLASTMESSAGEDATE REAL);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
                                 ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMOVIEDURATION INTEGER,
                                   ZTITLE TEXT, ZMEDIALOCALPATH TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCONTACTNAME TEXT, ZFIRSTNAME TEXT,
                                     ZMEMBERJID TEXT);
        """
    )
    conn.executemany(
        "INSERT INTO ZWACHATSESSION VALUES (?, ?, ?, ?)",
        [
            (1, "נועה כהן - יוגה", "111@lid", apple("2026-03-05T08:15:00")),
            (2, "Team 100%_done", "222@g.us", apple("2026-03-04T12:00:00")),
            (3, None, "972500000000@s.whatsapp.net", apple("2026-02-01T09:00:00")),
            (4, "\u202a+972 54\u20111234\u2011567\u202c", "444@lid", apple("2026-01-15T10:00:00")),
        ],
    )
    conn.execute("INSERT INTO ZWAGROUPMEMBER VALUES (1, 'Dana', NULL, '333@lid')")
    conn.executemany(
        "INSERT INTO ZWAMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (10, 1, apple("2026-03-02T09:14:49"), 0, 0, "נפגשים מחר?", None),
            (11, 1, apple("2026-03-02T09:15:04"), 1, 0, "כן", None),
            (12, 1, apple("2026-03-05T08:15:00"), 0, 3, None, None),
            (13, 1, apple("2026-03-05T08:20:00"), 0, 3, None, None),
            (14, 1, apple("2026-03-05T08:21:00"), 0, 3, None, None),
            (20, 2, apple("2026-03-04T12:00:00"), 0, 0, "hello", 1),
            (21, 2, apple("2026-03-04T12:01:00"), 0, 0, "evil", None),
        ],
    )
    conn.executemany(
        "INSERT INTO ZWAMEDIAITEM VALUES (?, ?, ?, ?, ?)",
        [
            (1, 12, 12, None, "Media/111@lid/a/b/voice.opus"),
            (2, 13, 5, None, None),
            (3, 14, 5, None, "../../outside.opus"),
        ],
    )
    conn.commit()
    conn.close()
    return root


@pytest.fixture
def db(container: Path):
    instance = WhatsAppDB(container)
    yield instance
    instance.close()
