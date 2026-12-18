from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
import wave

from voicecapture.audio import (
    AudioSource,
    RecordingSegment,
    RecordingSession,
    assign_source_aliases,
    build_pw_record_command,
    concatenate_segments,
)
from voicecapture.config import AppState, load_config, load_state, save_state
from voicecapture.transcribe import (
    TranscriptEntry,
    format_duration_ms,
    format_transcript,
    parse_timestamp_ms,
    parse_whisper_json,
)


def _write_test_wav(path: Path, frames: int, sample_rate: int = 16000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x01\x00" * frames)


class ConfigTests(unittest.TestCase):
    def test_load_config_creates_default_and_reads_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "voicecapture" / "config.toml"
            cfg = load_config(cfg_path)
            self.assertTrue(cfg_path.exists())
            self.assertTrue(cfg.keep_audio)
            self.assertEqual(cfg.language, "en")
            self.assertEqual(cfg.output_dir, Path("~/Documents/VoiceCapture").expanduser())

            cfg_path.write_text(
                'output_dir = "/tmp/my_tx"\nkeep_audio = false\nlanguage = "es"\n',
                encoding="utf-8",
            )
            cfg2 = load_config(cfg_path)
            self.assertEqual(cfg2.output_dir, Path("/tmp/my_tx"))
            self.assertFalse(cfg2.keep_audio)
            self.assertEqual(cfg2.language, "es")

    def test_state_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            save_state(
                AppState(selected_sources=["mic1", "spk1"], last_transcript="/tmp/a.txt"),
                state_path,
            )
            loaded = load_state(state_path)
            self.assertEqual(loaded.selected_sources, ["mic1", "spk1"])
            self.assertEqual(loaded.last_transcript, "/tmp/a.txt")


class AudioTests(unittest.TestCase):
    def test_assign_source_aliases_single_and_multiple(self) -> None:
        mic1 = AudioSource("mic1", "Mic 1", is_monitor=False)
        mic2 = AudioSource("mic2", "Mic 2", is_monitor=False)
        spk1 = AudioSource("spk1.monitor", "Speaker 1", is_monitor=True, monitor_of_sink="spk1")
        spk2 = AudioSource("spk2.monitor", "Speaker 2", is_monitor=True, monitor_of_sink="spk2")

        pair = assign_source_aliases([mic1, spk1])
        self.assertEqual([a.alias for a in pair], ["MIC", "SPK"])

        multi = assign_source_aliases([mic1, mic2, spk1, spk2])
        self.assertEqual([a.alias for a in multi], ["MIC1", "MIC2", "SPK1", "SPK2"])

        mixed = assign_source_aliases([mic1, mic2, spk1])
        self.assertEqual([a.alias for a in mixed], ["MIC1", "MIC2", "SPK"])

    def test_pw_record_command_uses_capture_sink_for_monitors(self) -> None:
        mic = AudioSource("internal_mic_filtered", "Mic", is_monitor=False)
        spk = AudioSource(
            "bluez_output.1.monitor",
            "Headset",
            is_monitor=True,
            monitor_of_sink="bluez_output.1",
        )
        mic_cmd = build_pw_record_command(mic, Path("/tmp/mic.wav"))
        self.assertIn("internal_mic_filtered", mic_cmd)
        self.assertNotIn("-P", mic_cmd)

        spk_cmd = build_pw_record_command(spk, Path("/tmp/spk.wav"))
        self.assertIn("bluez_output.1", spk_cmd)
        self.assertNotIn("bluez_output.1.monitor", spk_cmd)
        self.assertIn("-P", spk_cmd)
        self.assertIn("{ stream.capture.sink = true }", spk_cmd)

    def test_concatenate_segments_merges_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            seg1 = d / "seg1.wav"
            seg2 = d / "seg2.wav"
            out = d / "MIC.wav"
            _write_test_wav(seg1, 8000)
            _write_test_wav(seg2, 12000)

            merged = concatenate_segments(
                [
                    RecordingSegment(seg1, 0, datetime(2026, 12, 19, 1, 0, 0)),
                    RecordingSegment(seg2, 500, datetime(2026, 12, 19, 1, 1, 0)),
                ],
                out,
            )
            self.assertEqual(merged, out)
            self.assertTrue(out.exists())
            with wave.open(str(out), "rb") as w:
                self.assertEqual(w.getnframes(), 20000)
            self.assertFalse(seg1.exists())
            self.assertFalse(seg2.exists())


class TranscribeTests(unittest.TestCase):
    def test_duration_and_timestamp_helpers(self) -> None:
        self.assertEqual(format_duration_ms(0), "00:00:00")
        self.assertEqual(format_duration_ms(83_500), "00:01:23")
        self.assertEqual(format_duration_ms(3_661_000), "01:01:01")
        self.assertEqual(parse_timestamp_ms("01:02:03,450"), 3_723_450)
        self.assertEqual(parse_timestamp_ms("00:00:05.250"), 5_250)

    def test_parse_whisper_json_shifts_pause_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jp = Path(tmp) / "out.json"
            jp.write_text(
                json.dumps(
                    {
                        "transcription": [
                            {
                                "timestamps": {"from": "00:00:01,000", "to": "00:00:03,000"},
                                "offsets": {"from": 1000, "to": 3000},
                                "text": " Hello world",
                            },
                            {
                                "timestamps": {"from": "00:00:03,500", "to": "00:00:04,000"},
                                "offsets": {"from": 3500, "to": 4000},
                                "text": "   ",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            wall_start = datetime(2026, 12, 19, 10, 5, 0)
            entries = parse_whisper_json(jp, "MIC", rel_offset_ms=60_000, wall_start=wall_start)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].rel_start_ms, 61_000)
            self.assertEqual(entries[0].wall_time, datetime(2026, 12, 19, 10, 5, 1))
            self.assertEqual(entries[0].text, "Hello world")

    def test_format_transcript_sorts_chronologically_and_keeps_raw_text(self) -> None:
        mic = AudioSource("mic_node", "Internal Mic", is_monitor=False)
        spk = AudioSource("spk_node.monitor", "Monitor of Speaker", is_monitor=True)
        session = RecordingSession(
            session_id="2026-12-19_10-00-00",
            started_at=datetime(2026, 12, 19, 10, 0, 0),
            duration_ms=125_000,
            sources=assign_source_aliases([mic, spk]),
            audio_dir=Path("/tmp/audio"),
        )
        entries = [
            TranscriptEntry(7_000, datetime(2026, 12, 19, 10, 0, 7), "SPK", "Loud and clear."),
            TranscriptEntry(2_000, datetime(2026, 12, 19, 10, 0, 2), "MIC", "[BLANK_AUDIO] Hey!"),
        ]
        rendered = format_transcript(session, entries)
        self.assertIn("MIC = Internal Mic (mic_node)", rendered)
        self.assertIn("SPK = Monitor of Speaker (spk_node.monitor)", rendered)
        self.assertIn("Duration: 00:02:05", rendered)
        self.assertIn("[00:00:02 | 10:00:02] [MIC] [BLANK_AUDIO] Hey!", rendered)
        self.assertIn("[00:00:07 | 10:00:07] [SPK] Loud and clear.", rendered)
        self.assertLess(
            rendered.index("[00:00:02 | 10:00:02]"),
            rendered.index("[00:00:07 | 10:00:07]"),
        )


if __name__ == "__main__":
    unittest.main()
