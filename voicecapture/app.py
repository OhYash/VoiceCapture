"""Single-screen GTK4 + libadwaita dashboard for Voice Capture."""

from __future__ import annotations

from pathlib import Path
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from .audio import (  # noqa: E402
    AudioSource,
    MultiSourceRecorder,
    RecordingSession,
    cleanup_session_audio,
    finalize_session_audio,
    list_audio_sources,
)
from .config import (  # noqa: E402
    APP_ID,
    AppConfig,
    AppState,
    load_config,
    load_state,
    save_state,
)
from .transcribe import format_duration_ms, transcribe_session  # noqa: E402


class VoiceCaptureWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="Voice Capture")
        self.set_default_size(560, 680)
        self.set_size_request(420, 480)

        self.config: AppConfig = load_config()
        self.state: AppState = load_state()

        self._sources: list[AudioSource] = []
        self._switch_rows: dict[str, Adw.SwitchRow] = {}
        self._input_rows: list[Gtk.Widget] = []
        self._output_rows: list[Gtk.Widget] = []

        self._recorder: MultiSourceRecorder | None = None
        self._timer_id: int | None = None
        self._busy_transcribing = False
        self._quit_after_transcribe = False
        self._allow_close = False
        self._updating_switches = False

        self._build_ui()
        self.connect("close-request", self._on_close_request)

        self._refresh_sources()
        self._sync_ui_state()

    def _build_ui(self) -> None:
        css = Gtk.CssProvider()
        css.load_from_data(
            b"""
            .vc-timer {
                font-size: 36px;
                font-weight: 700;
                font-variant-numeric: tabular-nums;
            }
            .vc-status {
                font-size: 13px;
            }
            """
        )
        display = self.get_display()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

        toolbar_view = Adw.ToolbarView()
        self.set_content(toolbar_view)

        header = Adw.HeaderBar()
        toolbar_view.add_top_bar(header)

        self._refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Refresh audio sources",
        )
        self._refresh_btn.connect("clicked", lambda *_: self._refresh_sources())
        header.pack_start(self._refresh_btn)

        open_header_btn = Gtk.Button(
            icon_name="folder-open-symbolic",
            tooltip_text="Open transcript folder",
        )
        open_header_btn.connect("clicked", lambda *_: self._open_path(self.config.output_dir, is_dir=True))
        header.pack_end(open_header_btn)

        self._banner = Adw.Banner()
        self._banner.set_button_label("Dismiss")
        self._banner.set_revealed(False)
        self._banner.connect("button-clicked", lambda *_: self._banner.set_revealed(False))
        toolbar_view.add_top_bar(self._banner)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        toolbar_view.set_content(scrolled)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(640)
        clamp.set_margin_top(18)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(16)
        clamp.set_margin_end(16)
        scrolled.set_child(clamp)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        clamp.set_child(root_box)

        # --- Capture control card ---
        control_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        control_card.add_css_class("card")
        control_card.set_margin_bottom(4)

        control_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        control_inner.set_margin_top(20)
        control_inner.set_margin_bottom(20)
        control_inner.set_margin_start(20)
        control_inner.set_margin_end(20)
        control_card.append(control_inner)

        self._timer_label = Gtk.Label(label="00:00:00")
        self._timer_label.add_css_class("vc-timer")
        control_inner.append(self._timer_label)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_row.set_halign(Gtk.Align.CENTER)
        self._spinner = Gtk.Spinner()
        self._spinner.set_visible(False)
        status_row.append(self._spinner)

        self._status_label = Gtk.Label(label="Ready")
        self._status_label.add_css_class("vc-status")
        self._status_label.add_css_class("dim-label")
        status_row.append(self._status_label)
        control_inner.append(status_row)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_box.set_halign(Gtk.Align.CENTER)
        btn_box.set_margin_top(4)
        control_inner.append(btn_box)

        self._start_btn = Gtk.Button(label="Start")
        self._start_btn.add_css_class("suggested-action")
        self._start_btn.add_css_class("pill")
        self._start_btn.set_size_request(132, -1)
        self._start_btn.connect("clicked", self._on_start_clicked)
        btn_box.append(self._start_btn)

        self._pause_btn = Gtk.Button(label="Pause")
        self._pause_btn.add_css_class("pill")
        self._pause_btn.set_size_request(116, -1)
        self._pause_btn.set_visible(False)
        self._pause_btn.connect("clicked", self._on_pause_resume_clicked)
        btn_box.append(self._pause_btn)

        self._stop_btn = Gtk.Button(label="Stop")
        self._stop_btn.add_css_class("destructive-action")
        self._stop_btn.add_css_class("pill")
        self._stop_btn.set_size_request(116, -1)
        self._stop_btn.set_visible(False)
        self._stop_btn.connect("clicked", self._on_stop_clicked)
        btn_box.append(self._stop_btn)

        root_box.append(control_card)

        # --- Output path group ---
        output_group = Adw.PreferencesGroup(title="Transcript Output")
        root_box.append(output_group)

        self._output_row = Adw.ActionRow(
            title=GLib.markup_escape_text(str(self.config.output_dir)),
            subtitle=GLib.markup_escape_text(f"Configured in {self.config.config_path}"),
        )
        self._output_row.set_title_lines(2)
        self._output_row.set_subtitle_lines(2)
        open_folder_btn = Gtk.Button(label="Open")
        open_folder_btn.set_valign(Gtk.Align.CENTER)
        open_folder_btn.connect("clicked", lambda *_: self._open_path(self.config.output_dir, is_dir=True))
        self._output_row.add_suffix(open_folder_btn)
        output_group.add(self._output_row)

        self._latest_row = Adw.ActionRow(title="Latest transcript")
        self._latest_row.set_title_lines(2)
        self._latest_row.set_subtitle_lines(2)
        open_latest_btn = Gtk.Button(label="Open")
        open_latest_btn.set_valign(Gtk.Align.CENTER)
        open_latest_btn.connect("clicked", self._on_open_latest_clicked)
        self._latest_row.add_suffix(open_latest_btn)
        output_group.add(self._latest_row)
        self._update_latest_row()

        # --- Source groups ---
        self._inputs_group = Adw.PreferencesGroup(
            title="Inputs (Microphones)",
            description="Select one or more microphone sources to capture.",
        )
        root_box.append(self._inputs_group)

        self._outputs_group = Adw.PreferencesGroup(
            title="Outputs (Speakers / Monitors)",
            description="Select speaker or headset outputs to capture system audio.",
        )
        root_box.append(self._outputs_group)

    def _clear_group(self, group: Adw.PreferencesGroup, rows: list[Gtk.Widget]) -> None:
        for row in rows:
            group.remove(row)
        rows.clear()

    def _refresh_sources(self) -> None:
        if self._recorder is not None or self._busy_transcribing:
            return

        selected_names = set(self._get_selected_source_names() or self.state.selected_sources)
        self._clear_group(self._inputs_group, self._input_rows)
        self._clear_group(self._outputs_group, self._output_rows)
        self._switch_rows.clear()

        try:
            self._sources = list_audio_sources()
        except Exception as exc:
            self._sources = []
            self._show_banner(f"Failed to list audio sources: {exc}")
            return

        self._updating_switches = True
        try:
            inputs = [s for s in self._sources if not s.is_monitor]
            outputs = [s for s in self._sources if s.is_monitor]

            if not inputs:
                empty = Adw.ActionRow(title="No input sources found")
                self._inputs_group.add(empty)
                self._input_rows.append(empty)
            else:
                for src in inputs:
                    row = self._make_source_row(src, src.name in selected_names)
                    self._inputs_group.add(row)
                    self._input_rows.append(row)
                    self._switch_rows[src.name] = row

            if not outputs:
                empty = Adw.ActionRow(title="No output monitor sources found")
                self._outputs_group.add(empty)
                self._output_rows.append(empty)
            else:
                for src in outputs:
                    row = self._make_source_row(src, src.name in selected_names)
                    self._outputs_group.add(row)
                    self._output_rows.append(row)
                    self._switch_rows[src.name] = row
        finally:
            self._updating_switches = False

        self._sync_ui_state()

    def _make_source_row(self, src: AudioSource, active: bool) -> Adw.SwitchRow:
        row = Adw.SwitchRow()
        row.set_title(GLib.markup_escape_text(src.description))
        row.set_subtitle(GLib.markup_escape_text(src.name))
        row.set_title_lines(2)
        row.set_subtitle_lines(2)
        row.set_active(active)
        row.connect("notify::active", self._on_source_toggled)
        return row

    def _on_source_toggled(self, *_args: object) -> None:
        if self._updating_switches:
            return
        self.state.selected_sources = self._get_selected_source_names()
        try:
            save_state(self.state)
        except OSError:
            pass
        self._sync_ui_state()

    def _get_selected_source_names(self) -> list[str]:
        return [name for name, row in self._switch_rows.items() if row.get_active()]

    def _get_selected_sources(self) -> list[AudioSource]:
        selected = set(self._get_selected_source_names())
        return [src for src in self._sources if src.name in selected]

    def _sync_ui_state(self) -> None:
        recording_state = self._recorder.state if self._recorder is not None else "idle"
        selected_count = len(self._get_selected_source_names())
        is_idle = recording_state == "idle" and not self._busy_transcribing

        self._refresh_btn.set_sensitive(is_idle)
        for row in self._switch_rows.values():
            row.set_sensitive(is_idle)

        if self._busy_transcribing:
            self._start_btn.set_visible(False)
            self._pause_btn.set_visible(False)
            self._stop_btn.set_visible(False)
            self._spinner.set_visible(True)
            self._spinner.start()
        elif recording_state == "idle":
            self._start_btn.set_visible(True)
            self._start_btn.set_sensitive(selected_count > 0)
            self._pause_btn.set_visible(False)
            self._stop_btn.set_visible(False)
            self._spinner.stop()
            self._spinner.set_visible(False)
        elif recording_state == "recording":
            self._start_btn.set_visible(False)
            self._pause_btn.set_visible(True)
            self._pause_btn.set_label("Pause")
            self._stop_btn.set_visible(True)
            self._spinner.stop()
            self._spinner.set_visible(False)
        elif recording_state == "paused":
            self._start_btn.set_visible(False)
            self._pause_btn.set_visible(True)
            self._pause_btn.set_label("Resume")
            self._stop_btn.set_visible(True)
            self._spinner.stop()
            self._spinner.set_visible(False)

    def _update_latest_row(self) -> None:
        latest = self.state.last_transcript
        if latest and Path(latest).exists():
            path = Path(latest)
            self._latest_row.set_subtitle(GLib.markup_escape_text(path.name))
            self._latest_row.set_visible(True)
        else:
            self._latest_row.set_visible(False)

    def _show_banner(self, message: str) -> None:
        self._banner.set_title(GLib.markup_escape_text(message))
        self._banner.set_revealed(True)

    def _start_timer(self) -> None:
        if self._timer_id is not None:
            return
        self._timer_id = GLib.timeout_add(200, self._on_timer_tick)

    def _stop_timer(self) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None

    def _on_timer_tick(self) -> bool:
        if self._recorder is None:
            self._timer_id = None
            return False
        self._timer_label.set_label(format_duration_ms(self._recorder.elapsed_ms))
        return True

    def _on_start_clicked(self, *_args: object) -> None:
        selected = self._get_selected_sources()
        if not selected:
            self._show_banner("Select at least one audio source before starting.")
            return

        self._banner.set_revealed(False)
        self.config = load_config()
        self._output_row.set_title(GLib.markup_escape_text(str(self.config.output_dir)))

        self.state.selected_sources = [s.name for s in selected]
        try:
            save_state(self.state)
        except OSError:
            pass

        try:
            recorder = MultiSourceRecorder(selected, self.config.audio_root)
            recorder.start()
        except Exception as exc:
            self._show_banner(f"Could not start recording: {exc}")
            return

        self._recorder = recorder
        self._timer_label.set_label("00:00:00")
        count_label = f"{len(selected)} source" if len(selected) == 1 else f"{len(selected)} sources"
        self._status_label.set_label(f"Recording ({count_label})")
        self._start_timer()
        self._sync_ui_state()

    def _on_pause_resume_clicked(self, *_args: object) -> None:
        if self._recorder is None:
            return
        try:
            if self._recorder.state == "recording":
                self._recorder.pause()
                self._timer_label.set_label(format_duration_ms(self._recorder.elapsed_ms))
                self._status_label.set_label("Paused")
            elif self._recorder.state == "paused":
                self._recorder.resume()
                n = len(self._recorder.assigned_sources)
                count_label = f"{n} source" if n == 1 else f"{n} sources"
                self._status_label.set_label(f"Recording ({count_label})")
        except Exception as exc:
            self._show_banner(f"Pause/Resume error: {exc}")
        self._sync_ui_state()

    def _on_stop_clicked(self, *_args: object) -> None:
        self._stop_and_transcribe(quit_after=False)

    def _stop_and_transcribe(self, quit_after: bool) -> None:
        if self._recorder is None:
            return
        self._stop_timer()
        recorder = self._recorder
        self._recorder = None
        self._busy_transcribing = True
        self._quit_after_transcribe = quit_after
        self._status_label.set_label("Stopping capture…")
        self._sync_ui_state()

        worker = threading.Thread(
            target=self._transcribe_worker,
            args=(recorder, self.config),
            daemon=True,
        )
        worker.start()

    def _transcribe_worker(self, recorder: MultiSourceRecorder, config: AppConfig) -> None:
        session: RecordingSession | None = None
        try:
            session = recorder.stop()
            GLib.idle_add(self._set_elapsed_label, session.duration_ms)

            def on_progress(done: int, total: int, alias: str) -> None:
                GLib.idle_add(
                    self._status_label.set_label,
                    f"Transcribing {done} of {total} ({alias})…",
                )

            transcript_path = transcribe_session(session, config, on_progress=on_progress)
            if config.keep_audio:
                finalize_session_audio(session)
            else:
                cleanup_session_audio(session)
            GLib.idle_add(self._on_transcribe_done, transcript_path, None, session.audio_dir)
        except Exception as exc:
            audio_dir = session.audio_dir if session is not None else recorder.audio_dir
            if session is not None:
                try:
                    finalize_session_audio(session)
                except Exception:
                    pass
            GLib.idle_add(self._on_transcribe_done, None, str(exc), audio_dir)

    def _set_elapsed_label(self, duration_ms: int) -> bool:
        self._timer_label.set_label(format_duration_ms(duration_ms))
        return False

    def _on_transcribe_done(
        self,
        transcript_path: Path | None,
        error: str | None,
        audio_dir: Path,
    ) -> bool:
        self._busy_transcribing = False
        if error is not None:
            self._status_label.set_label("Transcription failed — audio preserved")
            self._show_banner(f"{error} — audio saved in {audio_dir}")
        elif transcript_path is not None:
            self.state.last_transcript = str(transcript_path)
            try:
                save_state(self.state)
            except OSError:
                pass
            self._update_latest_row()
            self._status_label.set_label(f"Saved {transcript_path.name}")

        self._sync_ui_state()

        if self._quit_after_transcribe and error is None:
            self._allow_close = True
            self.close()
        self._quit_after_transcribe = False
        return False

    def _on_open_latest_clicked(self, *_args: object) -> None:
        if self.state.last_transcript:
            self._open_path(Path(self.state.last_transcript))

    def _open_path(self, path: Path, is_dir: bool = False) -> None:
        try:
            if is_dir:
                path.mkdir(parents=True, exist_ok=True)
            uri = path.resolve().as_uri()
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as exc:
            self._show_banner(f"Could not open {path}: {exc}")

    def _on_close_request(self, *_args: object) -> bool:
        if self._allow_close:
            return False

        if self._busy_transcribing:
            dialog = Adw.AlertDialog(
                heading="Transcription in Progress",
                body="Wait for transcription to finish before closing so your transcript is saved.",
            )
            dialog.add_response("ok", "OK")
            dialog.set_default_response("ok")
            dialog.present(self)
            return True

        if self._recorder is None:
            return False

        dialog = Adw.AlertDialog(
            heading="Recording Active",
            body="Stop and transcribe this recording before quitting, or discard it?",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard & Quit")
        dialog.add_response("stop", "Stop & Transcribe")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("stop", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("stop")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_close_dialog_response)
        dialog.present(self)
        return True

    def _on_close_dialog_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response == "stop":
            self._stop_and_transcribe(quit_after=True)
        elif response == "discard":
            self._stop_timer()
            if self._recorder is not None:
                self._recorder.discard()
                self._recorder = None
            self._allow_close = True
            self.close()


class VoiceCaptureApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self) -> None:
        window = self.props.active_window
        if window is None:
            window = VoiceCaptureWindow(self)
        window.present()
