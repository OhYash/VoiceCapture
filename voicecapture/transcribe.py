"""whisper-cli invocation, JSON parsing, chronological merge, and transcript formatting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Callable

from .audio import RecordingSegment, RecordingSession, _wav_has_audio_frames
from .config import AppConfig

_TS_RE = re.compile(r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{3})\s*$")


@dataclass(frozen=True)
class TranscriptEntry:
    rel_start_ms: int
    wall_time: datetime
    alias: str
    text: str
    segment_idx: int = 0
    entry_idx: int = 0


def format_duration_ms(ms: int) -> str:
    total_seconds = max(0, ms // 1000)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def parse_timestamp_ms(value: str) -> int:
    match = _TS_RE.match(value)
    if not match:
        return 0
    hours, minutes, seconds, millis = (int(part) for part in match.groups())
    return (((hours * 60) + minutes) * 60 + seconds) * 1000 + millis


def parse_whisper_json(
    json_path: Path,
    alias: str,
    rel_offset_ms: int,
    wall_start: datetime,
    segment_idx: int = 0,
) -> list[TranscriptEntry]:
    """Parse whisper-cli `-oj` output, shifting timestamps for pause offsets."""
    data = json.loads(json_path.read_text(encoding="utf-8"))
    items = data.get("transcription", [])
    entries: list[TranscriptEntry] = []

    for idx, item in enumerate(items):
        raw_text = str(item.get("text", ""))
        # Keep raw whisper-cli output untouched; skip only strictly empty entries.
        if not raw_text.strip():
            continue

        text = raw_text.strip()
        offsets = item.get("offsets") or {}
        if "from" in offsets and isinstance(offsets["from"], (int, float)):
            offset_ms = int(offsets["from"])
        else:
            ts_from = (item.get("timestamps") or {}).get("from", "00:00:00,000")
            offset_ms = parse_timestamp_ms(str(ts_from))

        rel_ms = rel_offset_ms + max(0, offset_ms)
        wall_dt = wall_start + timedelta(milliseconds=max(0, offset_ms))
        entries.append(
            TranscriptEntry(
                rel_start_ms=rel_ms,
                wall_time=wall_dt,
                alias=alias,
                text=text,
                segment_idx=segment_idx,
                entry_idx=idx,
            )
        )

    return entries


def format_transcript(session: RecordingSession, entries: list[TranscriptEntry]) -> str:
    """Format header + chronologically sorted transcript lines."""
    lines = [
        "Voice Capture Transcript",
        f"Started: {session.started_at.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Duration: {format_duration_ms(session.duration_ms)}",
        "",
        "Sources:",
    ]
    for item in session.sources:
        lines.append(f"  {item.alias} = {item.source.description} ({item.source.name})")
    lines.append("")

    ordered = sorted(
        entries,
        key=lambda e: (e.rel_start_ms, e.alias, e.segment_idx, e.entry_idx),
    )

    if not ordered:
        lines.append("(No speech transcribed.)")
    else:
        for entry in ordered:
            rel_str = format_duration_ms(entry.rel_start_ms)
            wall_str = entry.wall_time.strftime("%H:%M:%S")
            lines.append(f"[{rel_str} | {wall_str}] [{entry.alias}] {entry.text}")

    return "\n".join(lines) + "\n"


def _run_whisper_on_segment(
    config: AppConfig,
    alias: str,
    segment: RecordingSegment,
    segment_idx: int,
    work_dir: Path,
) -> list[TranscriptEntry]:
    if not _wav_has_audio_frames(segment.wav_path):
        return []

    out_prefix = work_dir / f"{alias}_seg{segment_idx:03d}"
    cmd = [
        config.whisper_bin,
        "-m",
        str(config.whisper_model),
        "-f",
        str(segment.wav_path),
        "-l",
        config.language,
        "-oj",
        "-of",
        str(out_prefix),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        if not detail:
            detail = f"exit code {proc.returncode}"
        raise RuntimeError(f"whisper-cli failed ({detail})")

    json_path = out_prefix.with_suffix(".json")
    if not json_path.exists():
        raise RuntimeError(f"whisper-cli did not produce expected JSON: {json_path.name}")

    return parse_whisper_json(
        json_path=json_path,
        alias=alias,
        rel_offset_ms=segment.rel_start_ms,
        wall_start=segment.wall_start,
        segment_idx=segment_idx,
    )


def transcribe_session(
    session: RecordingSession,
    config: AppConfig,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> Path:
    """Transcribe every recorded segment, write <output_dir>/<session_id>.txt, return its path."""
    whisper_path = Path(config.whisper_bin)
    if not whisper_path.exists():
        raise RuntimeError(f"Whisper binary not found: {config.whisper_bin}")
    if not config.whisper_model.exists():
        raise RuntimeError(f"Whisper model not found: {config.whisper_model}")

    tasks: list[tuple[str, int, RecordingSegment]] = []
    for item in session.sources:
        for idx, seg in enumerate(session.segments_by_alias.get(item.alias, []), start=1):
            if _wav_has_audio_frames(seg.wav_path):
                tasks.append((item.alias, idx, seg))

    total = len(tasks)
    all_entries: list[TranscriptEntry] = []

    with tempfile.TemporaryDirectory(prefix="voicecapture_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for done, (alias, seg_idx, seg) in enumerate(tasks, start=1):
            if on_progress is not None:
                on_progress(done, total, alias)
            entries = _run_whisper_on_segment(config, alias, seg, seg_idx, tmp_path)
            all_entries.extend(entries)

    config.output_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = config.output_dir / f"{session.session_id}.txt"
    transcript_text = format_transcript(session, all_entries)
    transcript_path.write_text(transcript_text, encoding="utf-8")
    return transcript_path
