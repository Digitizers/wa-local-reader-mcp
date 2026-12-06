from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from wa_local_reader_mcp.db import MAX_MESSAGES, WhatsAppDB, WhatsAppError


def test_find_chats_by_name_and_number(db):
    chats = db.find_chats("נועה")
    assert [c["chat_id"] for c in chats] == [1]
    assert chats[0]["kind"] == "person"
    assert chats[0]["last_message_at"] == "2026-03-05T08:15:00"
    assert [c["chat_id"] for c in db.find_chats("9725000")] == [3]


def test_find_chats_by_digits_matches_lid_chat_name(db):
    # LID chat: number only in the name, wrapped in bidi marks with U+2011 hyphens.
    assert [c["chat_id"] for c in db.find_chats("1234567")] == [4]
    assert [c["chat_id"] for c in db.find_chats("+972 54-123-4567")] == [4]
    assert [c["chat_id"] for c in db.find_chats("054 1234567")] == []
    # A digit query still finds phone JIDs; a non-digit query keeps plain substring matching.
    assert [c["chat_id"] for c in db.find_chats("972500")] == [3]
    assert db.find_chats("54x1234") == []


def test_find_chats_escapes_like_wildcards(db):
    assert [c["chat_id"] for c in db.find_chats("100%_")] == [2]
    # Unescaped, "%" and "_" would match every chat; escaped they match only the literal characters.
    assert [c["chat_id"] for c in db.find_chats("%")] == [2]
    assert [c["chat_id"] for c in db.find_chats("_")] == [2]
    assert db.find_chats("1_0") == []


def test_find_chats_requires_query(db):
    with pytest.raises(WhatsAppError):
        db.find_chats("   ")


def test_read_chat_is_chronological_and_labelled(db):
    result = db.read_chat(1, limit=3)
    assert result["name"].startswith("נועה")
    ids = [m["message_id"] for m in result["messages"]]
    assert ids == [12, 13, 14]
    assert result["messages"][0]["type"] == "audio"
    assert result["messages"][0]["media"] == {"duration_seconds": 12, "title": None, "downloaded": True}
    assert result["messages"][1]["media"]["downloaded"] is False
    assert result["has_more"] is True


def test_read_chat_before_pages_back(db):
    result = db.read_chat(1, limit=10, before="2026-03-03T00:00:00")
    assert [m["text"] for m in result["messages"]] == ["נפגשים מחר?", "כן"]
    assert result["messages"][1]["from_me"] is True
    assert result["has_more"] is False


def test_read_chat_limit_is_capped(db):
    assert len(db.read_chat(1, limit=10_000)["messages"]) <= MAX_MESSAGES


def test_read_chat_group_sender(db):
    messages = db.read_chat(2)["messages"]
    assert messages[0]["sender"] == "Dana"
    assert "sender" not in messages[1]


def test_read_chat_unknown_chat(db):
    with pytest.raises(WhatsAppError):
        db.read_chat(999)


def test_bad_before_value(db):
    with pytest.raises(WhatsAppError):
        db.read_chat(1, before="yesterday")


def test_voice_note_path_resolves_inside_container(db, container):
    path, chat_id, name = db.voice_note_path(12)
    assert path == (container / "Message/Media/111@lid/a/b/voice.opus").resolve()
    assert chat_id == 1 and name.startswith("נועה")


def test_voice_note_not_downloaded(db):
    with pytest.raises(WhatsAppError, match="not on this Mac"):
        db.voice_note_path(13)


def test_voice_note_path_traversal_refused(db, container):
    (container.parent / "outside.opus").write_bytes(b"x")
    with pytest.raises(WhatsAppError, match="outside"):
        db.voice_note_path(14)


def test_voice_note_rejects_non_audio(db):
    with pytest.raises(WhatsAppError, match="not a voice note"):
        db.voice_note_path(10)


def test_connection_cannot_write(db):
    db.find_chats("x")  # opens the connection
    with pytest.raises(sqlite3.DatabaseError):
        db._conn.execute("DELETE FROM ZWAMESSAGE")


def test_no_transaction_left_open(db):
    db.read_chat(1)
    assert db._conn.in_transaction is False


def test_reads_uncheckpointed_wal_rows(container):
    reader = WhatsAppDB(container)
    try:
        assert len(reader.find_chats("Late")) == 0
        writer = sqlite3.connect(container / "ChatStorage.sqlite")
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("INSERT INTO ZWACHATSESSION VALUES (9, 'Late chat', '999@lid', 1.0)")
        writer.commit()
        assert [c["chat_id"] for c in reader.find_chats("Late")] == [9]
        writer.close()
    finally:
        reader.close()


def test_missing_database(tmp_path: Path):
    with pytest.raises(WhatsAppError, match="not found"):
        WhatsAppDB(tmp_path).find_chats("x")


def test_cursor_paging_never_skips_same_timestamp(container):
    import sqlite3 as _sqlite3

    from conftest import apple

    conn = _sqlite3.connect(container / "ChatStorage.sqlite")
    same = apple("2026-03-05T08:21:00")
    conn.execute("INSERT INTO ZWAMESSAGE VALUES (15, 1, ?, 0, 0, 'twin', NULL)", (same,))
    conn.commit()
    conn.close()
    reader = WhatsAppDB(container)
    try:
        seen, cursor = [], None
        while True:
            page = reader.read_chat(1, limit=1, before_message_id=cursor)
            seen += [m["message_id"] for m in page["messages"]]
            cursor = page["next_before_message_id"]
            if cursor is None:
                break
        assert seen == [15, 14, 13, 12, 11, 10]
    finally:
        reader.close()


def test_cursor_from_another_chat_is_refused(db):
    with pytest.raises(WhatsAppError, match="not in chat"):
        db.read_chat(1, before_message_id=20)


def test_changed_schema_gives_clear_error(container):
    import sqlite3 as _sqlite3

    conn = _sqlite3.connect(container / "ChatStorage.sqlite")
    conn.execute("ALTER TABLE ZWAMEDIAITEM RENAME COLUMN ZMEDIALOCALPATH TO ZLOCALPATH2")
    conn.commit()
    conn.close()
    reader = WhatsAppDB(container)
    with pytest.raises(WhatsAppError, match="ZWAMEDIAITEM.ZMEDIALOCALPATH"):
        reader.find_chats("x")
    assert reader._conn is None
