# Voice Capture

Simple single-screen GTK4 + libadwaita desktop app for recording one or more PipeWire audio sources (microphones + speaker/sink monitors) simultaneously and generating chronologically merged, source-attributed transcripts with local `whisper.cpp`.

![Voice Capture dashboard](assets/screenshot.png)

See [SPEC.md](SPEC.md) for the full design decisions.

## Run

```bash
./run.sh
```

Or install the desktop launcher:

```bash
chmod +x run.sh
cp voicecapture.desktop ~/.local/share/applications/voicecapture.desktop
```

## Configuration

On first launch, Voice Capture creates `~/.config/voicecapture/config.toml`:

```toml
output_dir = "~/Documents/VoiceCapture"
keep_audio = true
whisper_bin = "/usr/bin/whisper-cli"
whisper_model = "/home/yash-tg/.cache/hyperframes/whisper/models/ggml-tiny.en.bin"
language = "en"
```

- Transcripts are saved to `<output_dir>/<YYYY-MM-DD_HH-MM-SS>.txt`.
- When `keep_audio = true` (or if transcription fails), per-source 16 kHz mono WAV tracks are kept under `<output_dir>/audio/<YYYY-MM-DD_HH-MM-SS>/<alias>.wav`.
- Last selected sources and the latest transcript path are persisted separately in `~/.local/state/voicecapture/state.json`.

## Note on `whisper-cli`

Requires a working `whisper-cli` binary (verified with `whisper-cpp 1.9.5-2`). If transcription fails for any reason, recorded WAV files are always preserved under `<output_dir>/audio/<YYYY-MM-DD_HH-MM-SS>/`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
