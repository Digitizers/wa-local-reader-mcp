"""Local speech-to-text for voice notes: ffmpeg to 16 kHz WAV, then whisper.cpp.

The original audio file is only read. All intermediate files live in a
temporary directory that is removed when the call ends.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .db import WhatsAppError

DEFAULT_MODEL = Path.home() / ".cache/whisper-cpp/ggml-large-v3-turbo.bin"
TIMEOUT_SECONDS = 300


def _binary(env_name: str, default: str) -> str:
    found = os.environ.get(env_name) or shutil.which(default)
    if not found:
        raise WhatsAppError(f"{default} is not installed (or set {env_name}).")
    return found


def transcribe(audio: Path, language: str = "he") -> str:
    ffmpeg = _binary("WA_LOCAL_READER_FFMPEG", "ffmpeg")
    whisper = _binary("WA_LOCAL_READER_WHISPER", "whisper-cli")
    model = Path(os.environ.get("WA_LOCAL_READER_WHISPER_MODEL", str(DEFAULT_MODEL))).expanduser()
    if not model.is_file():
        raise WhatsAppError(f"Whisper model not found at {model} (set WA_LOCAL_READER_WHISPER_MODEL).")
    if not language.isalpha() or len(language) > 8:
        raise WhatsAppError("language must be a short code such as 'he' or 'en', or 'auto'.")

    with tempfile.TemporaryDirectory(prefix="wa-voice-") as tmp:
        wav = Path(tmp) / "note.wav"
        out_base = Path(tmp) / "note"
        try:
            subprocess.run(
                [ffmpeg, "-loglevel", "error", "-nostdin", "-y", "-i", str(audio), "-ar", "16000", "-ac", "1",
                 str(wav)],
                check=True, capture_output=True, timeout=TIMEOUT_SECONDS,
            )
            subprocess.run(
                [whisper, "-m", str(model), "-l", language, "-f", str(wav), "-otxt", "-of", str(out_base),
                 "-np", "-t", "8"],
                check=True, capture_output=True, timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise WhatsAppError("Transcription timed out.") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode("utf-8", "replace").strip()[-300:]
            raise WhatsAppError(f"Transcription failed: {detail or exc}") from exc
        text_file = out_base.with_suffix(".txt")
        if not text_file.is_file():
            raise WhatsAppError("Transcription produced no text.")
        return " ".join(line.strip() for line in text_file.read_text("utf-8").splitlines() if line.strip())
