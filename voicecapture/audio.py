"""PipeWire source discovery, aliasing, multi-source pw-record capture, and WAV merging."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import shutil
import signal
import subprocess
import time
import wave

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_FORMAT = "s16"


@dataclass(frozen=True)
class AudioSource:
    name: str
    description: str
    is_monitor: bool
    state: str = ""
    monitor_of_sink: str | None = None

    @property
    def pw_target(self) -> str:
        """PipeWire target node name (sink name without .monitor for monitors)."""
        if self.is_monitor:
            if self.monitor_of_sink:
                return self.monitor_of_sink
            return self.name.removesuffix(".monitor")
        return self.name


@dataclass(frozen=True)
class AssignedSource:
    alias: str
    source: AudioSource


@dataclass(frozen=True)
class RecordingSegment:
    wav_path: Path
    rel_start_ms: int
    wall_start: datetime


@dataclass
class RecordingSession:
    session_id: str
    started_at: datetime
    duration_ms: int
    sources: list[AssignedSource]
    audio_dir: Path
    segments_by_alias: dict[str, list[RecordingSegment]] = field(default_factory=dict)
    final_wavs_by_alias: dict[str, Path] = field(default_factory=dict)


def list_audio_sources() -> list[AudioSource]:
    """Query PipeWire/PulseAudio sources via `pactl --format=json list sources`."""
    proc = subprocess.run(
        ["pactl", "--format=json", "list", "sources"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or f"pactl exited with code {proc.returncode}"
        raise RuntimeError(f"Could not list audio sources: {err}")

    raw_sources = json.loads(proc.stdout)
    sources: list[AudioSource] = []

    for item in raw_sources:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        props = item.get("properties") or {}
        device_class = props.get("device.class")
        is_monitor = device_class == "monitor" or name.endswith(".monitor")
        monitor_of_sink = None
        if is_monitor:
            monitor_of_sink = name.removesuffix(".monitor")

        description = str(item.get("description") or name).strip()
        state = str(item.get("state") or "").strip()

        sources.append(
            AudioSource(
                name=name,
                description=description,
                is_monitor=is_monitor,
                state=state,
                monitor_of_sink=monitor_of_sink,
            )
        )

    # Inputs first, then monitors; alphabetical by description inside each group.
    sources.sort(key=lambda s: (s.is_monitor, s.description.lower(), s.name.lower()))
    return sources


def assign_source_aliases(sources: list[AudioSource]) -> list[AssignedSource]:
    """Assign semantic variable names: MIC/SPK, or MIC1/MIC2/SPK1/SPK2 when >1 of a kind."""
    mic_count = sum(1 for s in sources if not s.is_monitor)
    spk_count = sum(1 for s in sources if s.is_monitor)

    mic_idx = 0
    spk_idx = 0
    assigned: list[AssignedSource] = []

    for src in sources:
        if src.is_monitor:
            spk_idx += 1
            alias = "SPK" if spk_count == 1 else f"SPK{spk_idx}"
        else:
            mic_idx += 1
            alias = "MIC" if mic_count == 1 else f"MIC{mic_idx}"
        assigned.append(AssignedSource(alias=alias, source=src))

    return assigned


def build_pw_record_command(source: AudioSource, output_path: Path) -> list[str]:
    """Build pw-record command; uses stream.capture.sink=true for monitor sources."""
    cmd = [
        "pw-record",
        "--target",
        source.pw_target,
    ]
    if source.is_monitor:
        cmd.extend(["-P", "{ stream.capture.sink = true }"])
    cmd.extend(
        [
            "--rate",
            str(SAMPLE_RATE),
            "--channels",
            str(CHANNELS),
            "--format",
            SAMPLE_FORMAT,
            str(output_path),
        ]
    )
    return cmd


def _stop_process(proc: subprocess.Popen[bytes]) -> str:
    """Stop pw-record cleanly with SIGINT so WAV headers are finalized."""
    if proc.poll() is not None:
        _, err = proc.communicate()
        return (err or b"").decode("utf-8", errors="replace").strip()

    proc.send_signal(signal.SIGINT)
    try:
        _, err = proc.communicate(timeout=3.0)
        return (err or b"").decode("utf-8", errors="replace").strip()
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=1.5)
            return (err or b"").decode("utf-8", errors="replace").strip()
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate()
            return (err or b"").decode("utf-8", errors="replace").strip()


def _wav_has_audio_frames(path: Path) -> bool:
    if not path.exists() or path.stat().st_size <= 44:
        return False
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() > 0
    except (wave.Error, EOFError, OSError):
        return False


def concatenate_segments(segments: list[RecordingSegment], output_path: Path) -> Path | None:
    """Merge segment WAV files for a single source into output_path."""
    valid = [seg.wav_path for seg in segments if _wav_has_audio_frames(seg.wav_path)]
    if not valid:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if len(valid) == 1:
        if valid[0] != output_path:
            shutil.move(str(valid[0]), str(output_path))
        return output_path

    tmp_out = output_path.with_suffix(".concat.wav")
    params = None
    with wave.open(str(tmp_out), "wb") as out_wav:
        for seg_path in valid:
            with wave.open(str(seg_path), "rb") as in_wav:
                if params is None:
                    params = in_wav.getparams()
                    out_wav.setnchannels(params.nchannels)
                    out_wav.setsampwidth(params.sampwidth)
                    out_wav.setframerate(params.framerate)
                while True:
                    chunk = in_wav.readframes(16000)
                    if not chunk:
                        break
                    out_wav.writeframes(chunk)

    tmp_out.replace(output_path)
    for seg_path in valid:
        if seg_path != output_path and seg_path.exists():
            seg_path.unlink()
    return output_path


def cleanup_session_audio(session: RecordingSession) -> None:
    """Remove all WAV files and empty session audio directory."""
    for segs in session.segments_by_alias.values():
        for seg in segs:
            if seg.wav_path.exists():
                seg.wav_path.unlink(missing_ok=True)
    for wav in session.final_wavs_by_alias.values():
        if wav.exists():
            wav.unlink(missing_ok=True)
    if session.audio_dir.exists():
        try:
            session.audio_dir.rmdir()
        except OSError:
            pass
    # Also remove audio root if now empty.
    if session.audio_dir.parent.exists():
        try:
            session.audio_dir.parent.rmdir()
        except OSError:
            pass


def finalize_session_audio(session: RecordingSession) -> dict[str, Path]:
    """Concatenate per-segment WAVs into <audio_dir>/<alias>.wav for each source."""
    finals: dict[str, Path] = {}
    for item in session.sources:
        segs = session.segments_by_alias.get(item.alias, [])
        if not segs:
            continue
        target = session.audio_dir / f"{item.alias}.wav"
        merged = concatenate_segments(segs, target)
        if merged is not None:
            finals[item.alias] = merged
        # Remove any leftover zero-byte segment files.
        for seg in segs:
            if seg.wav_path != merged and seg.wav_path.exists():
                seg.wav_path.unlink(missing_ok=True)
    session.final_wavs_by_alias = finals
    return finals


class MultiSourceRecorder:
    """Captures one or more PipeWire sources simultaneously with Pause/Resume support."""

    def __init__(self, sources: list[AudioSource], audio_root: Path) -> None:
        if not sources:
            raise ValueError("Select at least one audio source to record.")

        self.started_at = datetime.now()
        self.session_id = self.started_at.strftime("%Y-%m-%d_%H-%M-%S")
        self.assigned_sources = assign_source_aliases(sources)
        self.audio_dir = audio_root / self.session_id
        self.audio_dir.mkdir(parents=True, exist_ok=True)

        self._segments_by_alias: dict[str, list[RecordingSegment]] = {
            item.alias: [] for item in self.assigned_sources
        }
        self._active_procs: dict[str, subprocess.Popen[bytes]] = {}
        self._segment_index = 0
        self._accumulated_ms = 0
        self._segment_started_mono: float | None = None
        self._state = "idle"  # idle | recording | paused | stopped

    @property
    def state(self) -> str:
        return self._state

    @property
    def elapsed_ms(self) -> int:
        if self._state == "recording" and self._segment_started_mono is not None:
            delta = int((time.monotonic() - self._segment_started_mono) * 1000)
            return self._accumulated_ms + max(0, delta)
        return self._accumulated_ms

    def start(self) -> None:
        if self._state != "idle":
            return
        self._start_segment()

    def pause(self) -> None:
        if self._state != "recording":
            return
        self._stop_active_segment()
        self._state = "paused"

    def resume(self) -> None:
        if self._state != "paused":
            return
        self._start_segment()

    def stop(self) -> RecordingSession:
        if self._state == "recording":
            self._stop_active_segment()
        self._state = "stopped"
        return RecordingSession(
            session_id=self.session_id,
            started_at=self.started_at,
            duration_ms=self._accumulated_ms,
            sources=list(self.assigned_sources),
            audio_dir=self.audio_dir,
            segments_by_alias={k: list(v) for k, v in self._segments_by_alias.items()},
        )

    def discard(self) -> None:
        """Stop immediately and delete all recorded segment files."""
        session = self.stop()
        cleanup_session_audio(session)

    def _start_segment(self) -> None:
        self._segment_index += 1
        rel_start_ms = self._accumulated_ms
        wall_start = datetime.now()
        started_procs: dict[str, subprocess.Popen[bytes]] = {}

        try:
            for item in self.assigned_sources:
                wav_path = self.audio_dir / f"{item.alias}_seg{self._segment_index:03d}.wav"
                cmd = build_pw_record_command(item.source, wav_path)
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                started_procs[item.alias] = proc
                self._segments_by_alias[item.alias].append(
                    RecordingSegment(
                        wav_path=wav_path,
                        rel_start_ms=rel_start_ms,
                        wall_start=wall_start,
                    )
                )
        except Exception:
            for proc in started_procs.values():
                _stop_process(proc)
            raise

        self._active_procs = started_procs
        self._segment_started_mono = time.monotonic()
        self._state = "recording"

    def _stop_active_segment(self) -> None:
        if self._segment_started_mono is not None:
            delta = int((time.monotonic() - self._segment_started_mono) * 1000)
            self._accumulated_ms += max(0, delta)
            self._segment_started_mono = None

        procs = self._active_procs
        self._active_procs = {}
        for proc in procs.values():
            _stop_process(proc)
