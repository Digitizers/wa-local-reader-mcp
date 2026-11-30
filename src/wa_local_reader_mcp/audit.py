"""Append-only local log of who read what. Never leaves the Mac."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


def audit_path() -> Path:
    default = Path.home() / ".local/state/wa-local-reader-mcp/audit.jsonl"
    return Path(os.environ.get("WA_LOCAL_READER_AUDIT", str(default))).expanduser()


def record(tool: str, **fields) -> None:
    path = audit_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "tool": tool,
            "client_pid": os.getppid(),
            **fields,
        }
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        # The log must never block a read; a failure here is not worth failing the call.
        pass
