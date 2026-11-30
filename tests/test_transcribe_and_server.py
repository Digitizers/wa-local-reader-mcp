from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from wa_local_reader_mcp import server
from wa_local_reader_mcp.db import WhatsAppDB, WhatsAppError
from wa_local_reader_mcp.transcribe import transcribe


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch):
    ffmpeg = _script(tmp_path / "ffmpeg", 'for a; do last="$a"; done; echo wav > "$last"\n')
    # whisper-cli: write "<-of value>.txt"
    whisper = _script(
        tmp_path / "whisper-cli",
        'while [ $# -gt 0 ]; do if [ "$1" = "-of" ]; then out="$2"; fi; shift; done\n'
        'printf "שלום\\n  עולם \\n" > "$out.txt"\n',
    )
    model = tmp_path / "model.bin"
    model.write_bytes(b"m")
    monkeypatch.setenv("WA_LOCAL_READER_FFMPEG", str(ffmpeg))
    monkeypatch.setenv("WA_LOCAL_READER_WHISPER", str(whisper))
    monkeypatch.setenv("WA_LOCAL_READER_WHISPER_MODEL", str(model))
    return tmp_path


def test_transcribe_joins_lines(fake_tools, tmp_path):
    audio = tmp_path / "a.opus"
    audio.write_bytes(b"x")
    assert transcribe(audio, "he") == "שלום עולם"


def test_transcribe_rejects_bad_language(fake_tools, tmp_path):
    with pytest.raises(WhatsAppError):
        transcribe(tmp_path / "a.opus", "he; rm -rf /")


def test_transcribe_missing_model(fake_tools, monkeypatch, tmp_path):
    monkeypatch.setenv("WA_LOCAL_READER_WHISPER_MODEL", str(tmp_path / "nope.bin"))
    with pytest.raises(WhatsAppError, match="model not found"):
        transcribe(tmp_path / "a.opus")


@pytest.fixture
def wired(container, fake_tools, tmp_path, monkeypatch):
    log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("WA_LOCAL_READER_AUDIT", str(log))
    monkeypatch.setattr(server, "_db", WhatsAppDB(container))
    yield log
    server._db.close()


def test_tools_end_to_end_with_audit(wired):
    chats = server.find_chats("נועה")
    assert chats[0]["chat_id"] == 1
    chat = server.read_chat(1, limit=5)
    assert chat["messages"][-1]["message_id"] == 14
    note = server.transcribe_voice(12)
    assert note == {"message_id": 12, "chat": chats[0]["name"], "text": "שלום עולם"}
    entries = [json.loads(line) for line in wired.read_text("utf-8").splitlines()]
    assert [e["tool"] for e in entries] == ["find_chats", "read_chat", "transcribe_voice"]
    assert entries[1]["count"] == 5
    assert wired.stat().st_mode & 0o777 == 0o600


def test_tool_errors_are_returned_as_text(wired):
    assert "No chat with id" in server.read_chat(999)
    assert "not on this Mac" in server.transcribe_voice(13)
