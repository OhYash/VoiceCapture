"""TOML configuration and UI state persistence for Voice Capture."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tomllib

APP_ID = "dev.local.VoiceCapture"

DEFAULT_OUTPUT_DIR = "~/Documents/VoiceCapture"
DEFAULT_WHISPER_BIN = "/usr/bin/whisper-cli"
DEFAULT_WHISPER_MODEL = "/home/yash-tg/.cache/hyperframes/whisper/models/ggml-tiny.en.bin"
DEFAULT_LANGUAGE = "en"
DEFAULT_KEEP_AUDIO = True

DEFAULT_CONFIG_TEMPLATE = """# Voice Capture configuration
# Edit this file to change output path, audio retention, or Whisper settings.

output_dir = "{output_dir}"
keep_audio = {keep_audio}
whisper_bin = "{whisper_bin}"
whisper_model = "{whisper_model}"
language = "{language}"
"""


def get_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "voicecapture" / "config.toml"


def get_state_path() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "voicecapture" / "state.json"


@dataclass(frozen=True)
class AppConfig:
    output_dir: Path
    keep_audio: bool
    whisper_bin: str
    whisper_model: Path
    language: str
    config_path: Path

    @property
    def audio_root(self) -> Path:
        return self.output_dir / "audio"


def _escape_toml_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def load_config(path: Path | None = None) -> AppConfig:
    """Load config from TOML, creating a default file on first launch."""
    cfg_path = path if path is not None else get_config_path()

    if not cfg_path.exists():
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            DEFAULT_CONFIG_TEMPLATE.format(
                output_dir=_escape_toml_string(DEFAULT_OUTPUT_DIR),
                keep_audio="true" if DEFAULT_KEEP_AUDIO else "false",
                whisper_bin=_escape_toml_string(DEFAULT_WHISPER_BIN),
                whisper_model=_escape_toml_string(DEFAULT_WHISPER_MODEL),
                language=_escape_toml_string(DEFAULT_LANGUAGE),
            ),
            encoding="utf-8",
        )

    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)

    output_dir_str = str(raw.get("output_dir", DEFAULT_OUTPUT_DIR))
    keep_audio = bool(raw.get("keep_audio", DEFAULT_KEEP_AUDIO))
    whisper_bin = str(raw.get("whisper_bin", DEFAULT_WHISPER_BIN))
    whisper_model_str = str(raw.get("whisper_model", DEFAULT_WHISPER_MODEL))
    language = str(raw.get("language", DEFAULT_LANGUAGE)).strip() or DEFAULT_LANGUAGE

    return AppConfig(
        output_dir=Path(output_dir_str).expanduser(),
        keep_audio=keep_audio,
        whisper_bin=os.path.expanduser(whisper_bin),
        whisper_model=Path(whisper_model_str).expanduser(),
        language=language,
        config_path=cfg_path,
    )


@dataclass
class AppState:
    selected_sources: list[str]
    last_transcript: str | None = None


def load_state(path: Path | None = None) -> AppState:
    state_path = path if path is not None else get_state_path()
    if not state_path.exists():
        return AppState(selected_sources=[])
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppState(selected_sources=[])
    sources = data.get("selected_sources", [])
    if not isinstance(sources, list):
        sources = []
    last_transcript = data.get("last_transcript")
    if last_transcript is not None and not isinstance(last_transcript, str):
        last_transcript = None
    return AppState(
        selected_sources=[str(s) for s in sources],
        last_transcript=last_transcript,
    )


def save_state(state: AppState, path: Path | None = None) -> None:
    state_path = path if path is not None else get_state_path()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "selected_sources": state.selected_sources,
        "last_transcript": state.last_transcript,
    }
    tmp_path = state_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(state_path)
