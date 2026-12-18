# Voice Capture — Specification

## Overview
Simple, personal single-screen GTK4 + libadwaita desktop app for recording one or more PipeWire audio sources simultaneously (typically a microphone input and a speaker/sink monitor output) and producing a chronologically merged, source-attributed plain-text transcript via local `whisper.cpp` (`whisper-cli`).

## Locked Design Decisions

| Area | Decision |
| --- | --- |
| Tech stack | Python 3 + GTK4 + libadwaita (`PyGObject`), stdlib-only beyond system GTK/PipeWire |
| UI layout | Single-screen dashboard |
| Transcription timing | Post-stop (record cleanly first, then transcribe and merge) |
| Transcription backend | Local `whisper.cpp` via `whisper-cli` (Vulkan GPU, offline) |
| Default model | `/home/yash-tg/.cache/hyperframes/whisper/models/ggml-tiny.en.bin` (configurable) |
| Transcript post-processing | Keep raw `whisper-cli` output untouched (only sort chronologically and tag source) |
| Source variable naming | Semantic auto-labels: `MIC` / `SPK` (or `MIC1`, `MIC2`, `SPK1`, `SPK2`, ... when >1 of same type) |
| Timestamp format | Both relative to recording start and wall-clock: `[HH:MM:SS \| HH:MM:SS]` |
| Output file format | Plain text (`.txt`) with header defining source variables |
| File layout | Flat transcripts + matching audio subfolder: `<output_dir>/<timestamp>.txt` and `<output_dir>/audio/<timestamp>/<alias>.wav` |
| Audio retention | Keep raw WAV files by default (`keep_audio = true` in config); always keep if transcription fails |
| Config file | TOML at `~/.config/voicecapture/config.toml` (auto-created on first launch) |
| State persistence | Remember last selected sources in `~/.local/state/voicecapture/state.json` (does not overwrite user `config.toml`) |
| Controls | Start, Pause / Resume, Stop, Refresh sources, Open folder, Open latest transcript |
| Close while active | Confirm dialog: Stop & Transcribe, Discard & Quit, or Cancel |

## Configuration (`~/.config/voicecapture/config.toml`)

```toml
output_dir = "~/Documents/VoiceCapture"
keep_audio = true
whisper_bin = "/usr/bin/whisper-cli"
whisper_model = "/home/yash-tg/.cache/hyperframes/whisper/models/ggml-tiny.en.bin"
language = "en"
```

The dashboard displays `output_dir` read-only and never mutates `config.toml`.

## Audio Capture Details
- Sources are discovered via `pactl --format=json list sources` and grouped into:
  - **Inputs (Microphones):** regular sources (no `monitor_of_sink`, `device.class != "monitor"`, name does not end in `.monitor`)
  - **Outputs (Speakers / Monitors):** sink monitor sources
- Each source is recorded into its own 16 kHz mono 16-bit PCM WAV (`--rate 16000 --channels 1 --format s16`), matching Whisper's native input format without conversion.
- **PipeWire monitor routing:** For output monitor sources, `pw-record` MUST target the underlying sink name (without `.monitor`) and pass `-P '{ stream.capture.sink = true }'`. Passing the `.monitor` name directly to `pw-record --target` silently falls back to the default microphone source on PipeWire 1.6.
- Processes are stopped with `SIGINT` so `pw-record` finalizes valid WAV headers.
- **Pause / Resume:** Each resume starts a new segment file per source, recording `(segment_rel_offset_s, segment_start_wall_dt)`. On Stop:
  - Transcription runs per segment and shifts every Whisper segment timestamp by `segment_rel_offset_s` (relative) and `segment_start_wall_dt` (wall-clock), keeping both clocks exact across pauses.
  - All segments for each source are concatenated (via stdlib `wave`) into `<output_dir>/audio/<timestamp>/<alias>.wav` when `keep_audio = true` (or when transcription fails).

## Transcript Format

```text
Voice Capture Transcript
Started: 2026-12-19 01:45:00
Duration: 00:05:12

Sources:
  MIC = Internal Microphone (DC filtered) (internal_mic_filtered)
  SPK = Monitor of MZ-915 (bluez_output.30_21_93_85_71_3A.1.monitor)

[00:00:02 | 01:45:02] [MIC] Hey, can you hear me okay?
[00:00:07 | 01:45:07] [SPK] Yeah, loud and clear.
```

Lines are sorted chronologically by `(rel_start_ms, alias, raw_index)`. Empty/whitespace-only text lines are skipped; otherwise raw `whisper-cli` text is left untouched.

## Architecture

```text
VoiceCapture/
├── SPEC.md
├── README.md
├── run.sh                       # Convenience launcher
├── voicecapture.desktop         # Desktop entry template
├── voicecapture/
│   ├── __init__.py
│   ├── __main__.py              # Entry point
│   ├── config.py                # TOML config loading/defaults + UI state persistence
│   ├── audio.py                 # PipeWire source discovery, aliasing, pw-record recorder, WAV concat
│   ├── transcribe.py            # whisper-cli invocation, JSON parsing, chronological merge & formatter
│   └── app.py                   # GTK4 + libadwaita single-screen dashboard
└── tests/
    └── test_core.py             # Unit tests for config, aliasing, WAV concat, transcript formatting
```

## Environment Status
Verified working with `whisper-cpp` (`1.9.5-2`, `/usr/bin/whisper-cli`) against `ffmpeg 2:9.1-4` and `ggml-tiny.en.bin`. End-to-end transcription smoke test passed.
