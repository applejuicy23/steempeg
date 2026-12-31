"""Unit, offscreen Qt, and real FFmpeg smoke tests for re-rendering flat media files."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QWidget,
)

from steempeg.core.dash import health
from steempeg.render.output_formats import (
    is_valid_output_combo,
    output_extension,
    preferred_stream_copy_container,
)
from steempeg.render.queue import (
    RenderJob,
    RenderJobSettings,
    RenderQueue,
    compute_unique_output_path,
    job_from_dict,
)
from steempeg.render.target_size import clip_duration_and_height
from steempeg.ui.library.controller import LibraryMixin
from steempeg.ui.library.rendered_library import RenderedLibraryMixin
from steempeg.ui.render_controller import RenderMixin
from steempeg.ui.render_job_builder import (
    _file_render_meta,
    build_render_job_from_file,
    build_render_job_from_payload,
    collect_queue_add_payload,
    probe_media_file_render_defaults,
    resolve_render_params,
)
from steempeg.ui.render_thread import RenderThread

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FFMPEG = _REPO_ROOT / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
_FFPROBE = _REPO_ROOT / "bin" / ("ffprobe.exe" if os.name == "nt" else "ffprobe")


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _run_ffmpeg(*args: str) -> None:
    res = subprocess.run(
        [str(_FFMPEG), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(f"ffmpeg failed ({res.returncode}): {res.stderr}")


def _make_render_harness(tmp_dir: str, *, active_file: str = ""):
    _app()

    class _Harness(RenderedLibraryMixin, RenderMixin):
        pass

    h = _Harness()
    h.cache_dir = tmp_dir
    h.custom_destination = tmp_dir
    h.render_queue = RenderQueue()
    h.is_theater = False
    h.is_fullscreen = False
    h._library_panel_mode = "rendered"
    h._library_tabs = {"rendered": object()}
    h._rendered_media_path = active_file or None
    h._preview_clip_path = active_file or None
    h._is_rendering = False
    h._queue_batch_active = False
    h._queue_scheme_deferred = False
    h._pending_quality_populate = None
    h._deferred_quality_populate = None
    h._current_clip_has_audio = True
    h._current_source_has_video = True
    h._current_source_video_codec = ""
    h._current_source_audio_codec = ""
    h.current_orig_height = 1080
    h.current_orig_fps = 60
    h.current_orig_bitrate = 10.0
    h.current_orig_audio_bitrate = 192
    h._saved_real_encoder = ("libx264", "CPU (Software)")
    h._portable_shell = False
    h.custom_target_bitrate = 1500
    h.custom_target_height = -1
    h.custom_target_mb = 0
    h.custom_target_lossless = False

    class _FakeSourceBox(QLabel):
        def __init__(self):
            super().__init__()
            self.sources: list[str] = []

        def set_sources(self, paths):
            self.sources = list(paths)

    ui = SimpleNamespace()
    ui.source_label = _FakeSourceBox()
    ui.orig_res_label = QLabel()
    ui.label_duration = QLabel()
    ui.label_size = QLabel()
    ui.label_fps = QLabel()
    ui.label_vbitrate = QLabel()
    ui.label_abitrate = QLabel()
    ui.label_detailed_summary = QLabel()
    ui.label_location = QLabel()
    ui.label_audio_format = QLabel()
    ui.label_audio_bitrate = QLabel()
    ui.input_filename = QLineEdit("clip_rendered")
    ui.input_custom_abitrate = QLineEdit()
    ui.output_path_row = QWidget()
    ui.tab_video = QWidget()
    ui.tab_audio = QWidget()
    ui.btn_start = QPushButton("START RENDER")
    ui.check_audio_only = QCheckBox()
    ui.check_mute_audio = QCheckBox()
    ui.check_smart_renderer = QCheckBox()
    ui.check_smart_renderer.setChecked(True)
    ui.combo_quality = QComboBox()
    ui.combo_quality.addItems([
        "Direct Copy (Lossless, 1080p)",
        "720p (Good Quality)",
        "Target File Size...",
    ])
    ui.combo_fps = QComboBox()
    ui.combo_fps.addItems(["60 FPS (Original)", "30 FPS", "15 FPS"])
    ui.combo_bitrate = QComboBox()
    ui.combo_bitrate.addItems(["22.0 Mbps (Original)", "High - 12.0 Mbps"])
    ui.combo_codec = QComboBox()
    ui.combo_codec.addItems(["H.265 (HEVC)", "H.264 (AVC)", "AV1", "VP9"])
    ui.combo_encoder = QComboBox()
    ui.combo_encoder.addItem("CPU (Software)", "libx264")
    ui.combo_encode_speed = QComboBox()
    ui.combo_encode_speed.addItem("Balanced", "balanced")
    ui.combo_container = QComboBox()
    ui.combo_container.addItems(["MP4", "MKV", "MOV", "WebM"])
    ui.combo_audio_format = QComboBox()
    ui.combo_audio_format.addItems(["AAC", "MP3", "Opus", "FLAC", "WAV", "Copy"])
    ui.combo_audio_bitrate = QComboBox()
    ui.combo_audio_bitrate.addItems(["192 kbps", "128 kbps"])
    ui.combo_output_preset = QComboBox()
    ui.combo_output_preset.addItems(["Custom", "Share", "Edit", "Web"])
    ui.size_slider = SimpleNamespace(
        isVisible=lambda: False,
        setVisible=lambda _v: None,
        value=lambda: 0,
    )
    h.ui = ui
    h.btn_render_settings = QPushButton("Render Settings")
    h._desktop_render_layout_is_portable_like = lambda: True
    h._player_has_open_clip = lambda: bool(h._rendered_media_path or h._preview_clip_path)
    h.get_effective_duration = lambda: float(getattr(h, "current_clip_duration_sec", 10.0) or 10.0)
    h._library_chrome_is_empty = lambda: False
    h._is_valid_clip_path = os.path.isdir
    h.load_user_settings = lambda: {}
    h.update_status_indicator = lambda *a, **k: None
    h.refresh_player_header_info = lambda **k: None
    h._repaint_render_status_frame = lambda: None
    h._sync_portable_render_strip = lambda: None
    h._sync_start_render_icon = lambda **k: None
    h._revalidate_active_custom_preset = lambda: None
    h._resolved_rendered_meta = lambda path, name: (
        Path(path).stem, "", "", False, ""
    )
    h._rebuild_quality_preset_combo = lambda max_height=0, preserve_text="": None
    h._rebuild_audio_bitrate_combo = lambda: None
    h.update_bitrate_options = lambda: None
    return h


class FormatHelpersTests(unittest.TestCase):
    def test_output_extension_copy_maps_source_audio_codec(self):
        self.assertEqual(output_extension("MP4", True, "Copy", source_audio_codec="mp3"), ".mp3")
        self.assertEqual(output_extension("MP4", True, "Copy", source_audio_codec="opus"), ".opus")
        self.assertEqual(output_extension("MP4", True, "Copy", source_audio_codec="flac"), ".flac")
        self.assertEqual(output_extension("MP4", True, "Copy", source_audio_codec="vorbis"), ".ogg")
        self.assertEqual(
            output_extension("MP4", True, "Copy", source_audio_codec="pcm_s16le"), ".wav"
        )
        self.assertEqual(output_extension("MP4", True, "Copy", source_audio_codec="aac"), ".m4a")
        self.assertEqual(output_extension("MP4", True, "Copy"), ".m4a")

    def test_is_valid_output_combo_stream_copy_by_source_codecs(self):
        # VP9 + Opus fits WebM and MKV, not MP4 or MOV
        self.assertTrue(
            is_valid_output_combo(
                "WebM", "", "Copy", stream_copy=True,
                source_video_codec="vp9", source_audio_codec="opus",
            )
        )
        self.assertTrue(
            is_valid_output_combo(
                "MKV", "", "Copy", stream_copy=True,
                source_video_codec="vp9", source_audio_codec="opus",
            )
        )
        self.assertFalse(
            is_valid_output_combo(
                "MP4", "", "Copy", stream_copy=True,
                source_video_codec="vp9", source_audio_codec="opus",
            )
        )
        self.assertFalse(
            is_valid_output_combo(
                "MOV", "", "Copy", stream_copy=True,
                source_video_codec="vp9", source_audio_codec="opus",
            )
        )
        # HEVC + FLAC fits MKV only when audio is kept
        self.assertTrue(
            is_valid_output_combo(
                "MKV", "", "Copy", stream_copy=True,
                source_video_codec="hevc", source_audio_codec="flac",
            )
        )
        self.assertFalse(
            is_valid_output_combo(
                "MP4", "", "Copy", stream_copy=True,
                source_video_codec="hevc", source_audio_codec="flac",
            )
        )
        self.assertTrue(
            is_valid_output_combo(
                "MP4", "", "Copy", stream_copy=True, mute_audio=True,
                source_video_codec="hevc", source_audio_codec="flac",
            )
        )
        # H.264 + PCM fits MOV and MKV
        self.assertTrue(
            is_valid_output_combo(
                "MOV", "", "Copy", stream_copy=True,
                source_video_codec="h264", source_audio_codec="pcm_s16le",
            )
        )
        # DASH backwards compatibility when no source codecs are given
        self.assertFalse(is_valid_output_combo("WebM", "", "Copy", stream_copy=True))
        self.assertTrue(is_valid_output_combo("MP4", "", "Copy", stream_copy=True))

    def test_preferred_stream_copy_container(self):
        self.assertEqual(preferred_stream_copy_container(".webm", "vp9", "opus"), "WebM")
        self.assertEqual(preferred_stream_copy_container(".mp4", "h264", "aac"), "MP4")
        self.assertEqual(preferred_stream_copy_container(".mov", "h264", "pcm_s16le"), "MOV")
        self.assertEqual(preferred_stream_copy_container(".mkv", "hevc", "flac"), "MKV")
        self.assertEqual(preferred_stream_copy_container(".avi", "mpeg4", "mp3"), "MP4")
        self.assertEqual(preferred_stream_copy_container(".avi", "msmpeg4v3", "mp3"), "MKV")


class RenderedFileSourceTests(unittest.TestCase):
    def test_saved_queue_job_accepts_an_existing_media_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "finished.mp4"
            source.write_bytes(b"media")
            job = job_from_dict(
                {
                    "clip_path": str(source),
                    "game_name": "Finished",
                    "settings": {},
                }
            )
            self.assertIsNotNone(job)
            self.assertEqual(job.clip_path, str(source))

    def test_compute_unique_output_path_avoids_source_file_and_strips_avi_m4v(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_avi = Path(tmp) / "clip.avi"
            src_avi.write_bytes(b"x")
            out = compute_unique_output_path(tmp, "clip.avi", ".avi", avoid_path=str(src_avi))
            self.assertNotEqual(
                os.path.normcase(os.path.abspath(out)),
                os.path.normcase(os.path.abspath(src_avi)),
            )
            self.assertTrue(out.endswith("clip_1.avi"))

            out_m4v = compute_unique_output_path(tmp, "clip.m4v", ".mp4")
            self.assertTrue(out_m4v.endswith("clip.mp4"))

    def test_target_size_uses_flat_media_duration_and_height_and_audio_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "finished.mp3"
            source.write_bytes(b"media")
            job = RenderJob(
                clip_path=str(source),
                game_name="Audio",
                clip_date="",
                clip_time="",
                game_icon_path="",
                settings=RenderJobSettings(),
            )
            with patch(
                "steempeg.render.multi_trim.probe_media_streams",
                return_value={
                    "video": None,
                    "audio": {"duration": "8.25"},
                    "format": {"duration": "8.25"},
                },
            ):
                duration, height = clip_duration_and_height(job)
            self.assertEqual(duration, 8.25)
            self.assertEqual(height, 0)

    def test_probe_defaults_handles_video_muted_and_audio_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "sample.mp3"
            f.write_bytes(b"abc")
            with patch(
                "steempeg.render.multi_trim.probe_media_streams",
                return_value={
                    "video": None,
                    "audio": {"codec_name": "mp3", "bit_rate": "192000", "duration": "4.5"},
                    "format": {"duration": "4.5", "bit_rate": "192000"},
                    "has_video": False,
                    "has_audio": True,
                },
            ):
                d = probe_media_file_render_defaults(str(f))
            self.assertIsNotNone(d)
            self.assertFalse(d["has_video"])
            self.assertTrue(d["has_audio"])
            self.assertEqual(d["audio_codec_raw"], "mp3")
            self.assertEqual(d["audio_bitrate_kbps"], 192)
            self.assertEqual(d["file_size_bytes"], 3)

    def test_build_render_job_from_file_preserves_live_ui_and_seeds_non_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "game_clip.mp4"
            src.write_bytes(b"media")
            h = _make_render_harness(tmp, active_file=str(src))
            h.ui.combo_quality.setCurrentText("720p (Good Quality)")
            h.ui.combo_fps.setCurrentText("30 FPS")
            h.ui.combo_container.setCurrentText("MKV")
            h.ui.input_filename.setText("discord_cut")

            fake_defaults = {
                "has_video": True,
                "has_audio": True,
                "width": 1920,
                "height": 1080,
                "video_codec_raw": "h264",
                "audio_codec_raw": "aac",
                "codec_text": "H.264 (AVC)",
                "fps": 60,
                "bitrate_mbps": 15.0,
                "audio_bitrate_kbps": 192,
                "duration": 10.0,
                "file_size_bytes": 5,
            }
            with patch(
                "steempeg.ui.render_job_builder.probe_media_file_render_defaults",
                return_value=fake_defaults,
            ):
                job = build_render_job_from_file(h, str(src))
                self.assertIsNotNone(job)
                self.assertEqual(job.settings.quality_text, "720p (Good Quality)")
                self.assertEqual(job.settings.fps_text, "30 FPS")
                self.assertEqual(job.settings.container_format, "MKV")
                self.assertEqual(job.settings.output_basename, "discord_cut")
                self.assertEqual(job.settings.source_video_codec, "h264")
                self.assertEqual(job.settings.source_audio_codec, "aac")
                self.assertTrue(job.output_file.endswith("discord_cut.mkv"))

                # Non-preview file gets clean Direct Copy defaults
                other = Path(tmp) / "other.webm"
                other.write_bytes(b"media2")
                webm_defaults = {
                    **fake_defaults,
                    "video_codec_raw": "vp9",
                    "audio_codec_raw": "opus",
                    "codec_text": "VP9",
                }
                with patch(
                    "steempeg.ui.render_job_builder.probe_media_file_render_defaults",
                    return_value=webm_defaults,
                ):
                    other_job = build_render_job_from_file(h, str(other))
                self.assertIsNotNone(other_job)
                self.assertIn("Direct Copy", other_job.settings.quality_text)
                self.assertEqual(other_job.settings.container_format, "WebM")
                self.assertEqual(other_job.settings.output_basename, "other_rendered")

                # Async queue payload round-trip for file source
                payload = collect_queue_add_payload(h, str(src))
                self.assertIsNotNone(payload)
                self.assertTrue(payload.same_preview)
                built = build_render_job_from_payload(payload)
                self.assertIsNotNone(built)
                self.assertEqual(built.settings.quality_text, "720p (Good Quality)")
                self.assertEqual(built.settings.output_basename, "discord_cut")

    def test_ui_unlocks_dock_start_settings_and_blocks_dead_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "clip.webm"
            src.write_bytes(b"media")
            h = _make_render_harness(tmp, active_file=str(src))
            h.get_rendered_health_report = lambda _p: SimpleNamespace(
                level=health.ClipHealth.HEALTHY
            )
            self.assertTrue(h._should_show_render_dock())
            self.assertEqual(h._resolve_export_clip_path(), os.path.normpath(str(src)))

            h._sync_start_render_enabled(combo_valid=True)
            self.assertTrue(h.ui.btn_start.isEnabled())
            h._sync_dash_render_settings_button()
            self.assertTrue(h.btn_render_settings.isEnabled())

            # Populate UI for VP9/Opus webm snaps container to WebM
            with patch(
                "steempeg.ui.render_job_builder.probe_media_file_render_defaults",
                return_value={
                    "has_video": True,
                    "has_audio": True,
                    "width": 1280,
                    "height": 720,
                    "video_codec_raw": "vp9",
                    "audio_codec_raw": "opus",
                    "codec_text": "VP9",
                    "fps": 30,
                    "bitrate_mbps": 2.5,
                    "audio_bitrate_kbps": 128,
                    "duration": 5.0,
                    "file_size_bytes": 2 * 1024 * 1024,
                },
            ):
                h._populate_quality_options_for_file(str(src))
            self.assertEqual(h.ui.source_label.sources, [os.path.abspath(str(src))])
            self.assertEqual(h.ui.orig_res_label.text(), "Original resolution: 1280x720")
            self.assertEqual(h.ui.label_size.text(), "Size: 2.0 MB")
            self.assertEqual(h.ui.combo_container.currentText(), "WebM")

            # Audio-only file locks video tab off and audio-only on
            mp3 = Path(tmp) / "track.mp3"
            mp3.write_bytes(b"mp3")
            with patch(
                "steempeg.ui.render_job_builder.probe_media_file_render_defaults",
                return_value={
                    "has_video": False,
                    "has_audio": True,
                    "width": 0,
                    "height": 0,
                    "video_codec_raw": "",
                    "audio_codec_raw": "mp3",
                    "codec_text": "H.264 (AVC)",
                    "fps": 0,
                    "bitrate_mbps": 0.0,
                    "audio_bitrate_kbps": 192,
                    "duration": 3.0,
                    "file_size_bytes": 72000,
                },
            ):
                h._populate_quality_options_for_file(str(mp3))
            self.assertTrue(h.ui.check_audio_only.isChecked())
            self.assertFalse(h.ui.check_audio_only.isEnabled())
            self.assertFalse(h.ui.tab_video.isEnabled())
            self.assertTrue(h.ui.tab_audio.isEnabled())
            self.assertEqual(h.ui.combo_audio_format.currentText(), "MP3")

            # Dead rendered file never falls back to sticky Steam clip
            h._last_export_clip_path = tmp
            h.get_rendered_health_report = lambda _p: SimpleNamespace(
                level=health.ClipHealth.DEAD
            )
            self.assertIsNone(h._resolve_export_clip_path())
            h._sync_start_render_enabled(combo_valid=True)
            self.assertFalse(h.ui.btn_start.isEnabled())
            h._sync_dash_render_settings_button()
            self.assertFalse(h.btn_render_settings.isEnabled())


@unittest.skipUnless(_FFMPEG.is_file() and _FFPROBE.is_file(), "bundled ffmpeg not available")
class RealFfmpegRerenderSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        d = Path(cls._tmp.name)
        cls.mp4 = d / "src.mp4"
        cls.mkv = d / "src.mkv"
        cls.webm = d / "src.webm"
        cls.mov = d / "src.mov"
        cls.mp3 = d / "src.mp3"

        _run_ffmpeg(
            "-f", "lavfi", "-i", "testsrc=duration=2.5:size=320x180:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30",
            "-c:a", "aac", "-shortest", str(cls.mp4),
        )
        _run_ffmpeg(
            "-i", str(cls.mp4), "-c", "copy", str(cls.mkv),
        )
        _run_ffmpeg(
            "-f", "lavfi", "-i", "testsrc=duration=2.5:size=320x180:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-c:v", "libvpx-vp9", "-b:v", "400k", "-deadline", "realtime", "-cpu-used", "8",
            "-c:a", "libopus", "-shortest", str(cls.webm),
        )
        _run_ffmpeg(
            "-i", str(cls.mp4), "-c", "copy", str(cls.mov),
        )
        _run_ffmpeg(
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:a", "libmp3lame", "-b:a", "128k", str(cls.mp3),
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _exec_thread(self, **kwargs) -> tuple[bool, str, str]:
        result: list[tuple[bool, str, str]] = []
        t = RenderThread(**kwargs)
        t.finished_signal.connect(lambda ok, err, out: result.append((ok, err, out)))
        t.run()
        self.assertEqual(len(result), 1, "finished_signal must emit once")
        return result[0]

    def _common(self, src: Path, out: Path, **over):
        params = dict(
            mpd_paths=[str(src)],
            quality_text="Direct Copy (Lossless, 180p)",
            output_file=str(out),
            ffmpeg_exe=str(_FFMPEG),
            save_dir=str(out.parent),
            selected_encoder="libx264",
            video_bitrate="500k",
            fps_text="30 FPS (Original)",
            audio_only=False,
            mute_audio=False,
            audio_format="Copy",
            audio_bitrate_kbps="128k",
            target_scale_h=-1,
            trim_start_sec=-1.0,
            trim_duration_sec=-1.0,
            smart_renderer=True,
        )
        params.update(over)
        return params

    def test_overwrite_protection_rejects_same_source(self):
        ok, err, _ = self._exec_thread(**self._common(self.mp4, self.mp4))
        self.assertFalse(ok)
        self.assertIn("source file", err.lower())

    def test_mp4_copy_trim_reencode_webm_and_multitrim(self):
        d = Path(self._tmp.name)

        ok, err, out = self._exec_thread(**self._common(self.mp4, d / "mp4_copy.mp4"))
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(
                self.mp4, d / "mp4_copy_trim.mp4",
                trim_start_sec=0.3, trim_duration_sec=1.2,
                trim_ranges=[(0.3, 1.5)],
            )
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(
                self.mp4, d / "mp4_128p.mp4",
                quality_text="144p (Re-encode)", fps_text="30 FPS", audio_format="AAC",
            )
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(
                self.mp4, d / "mp4_to_vp9.webm",
                quality_text="144p (Re-encode)", fps_text="30 FPS",
                selected_encoder="libvpx-vp9", audio_format="Opus",
            )
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(
                self.mp4, d / "mp4_mt.mp4",
                quality_text="144p (Re-encode)", fps_text="30 FPS",
                audio_format="AAC", trim_ranges=[(0.1, 0.7), (1.1, 1.8)],
            )
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

    def test_mkv_webm_mov_direct_copy_trim_and_reencode(self):
        d = Path(self._tmp.name)

        for label, src, ext in (
            ("mkv", self.mkv, ".mkv"),
            ("webm", self.webm, ".webm"),
            ("mov", self.mov, ".mov"),
        ):
            ok, err, out = self._exec_thread(**self._common(src, d / f"{label}_copy{ext}"))
            self.assertTrue(ok, f"{label} copy failed: {err}")
            self.assertTrue(Path(out).is_file())

            ok, err, out = self._exec_thread(
                **self._common(
                    src, d / f"{label}_trim{ext}",
                    trim_start_sec=0.2, trim_duration_sec=1.0,
                    trim_ranges=[(0.2, 1.2)],
                )
            )
            self.assertTrue(ok, f"{label} trim failed: {err}")
            self.assertTrue(Path(out).is_file())

        for label, src in (("mkv", self.mkv), ("webm", self.webm)):
            ok, err, out = self._exec_thread(
                **self._common(
                    src, d / f"{label}_to_mp4.mp4",
                    quality_text="144p (Re-encode)", fps_text="30 FPS", audio_format="AAC",
                )
            )
            self.assertTrue(ok, f"{label}->mp4 failed: {err}")
            self.assertTrue(Path(out).is_file())

    def test_audio_only_mp3_flac_copy_and_trimmed(self):
        d = Path(self._tmp.name)

        ok, err, out = self._exec_thread(
            **self._common(self.mp3, d / "out.flac", audio_only=True, audio_format="FLAC")
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(self.mp3, d / "out_copy.mp3", audio_only=True, audio_format="Copy")
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

        ok, err, out = self._exec_thread(
            **self._common(
                self.mp3, d / "out_trim.mp3",
                audio_only=True, audio_format="MP3",
                trim_start_sec=0.2, trim_duration_sec=1.0,
                trim_ranges=[(0.2, 1.2)],
            )
        )
        self.assertTrue(ok, err)
        self.assertTrue(Path(out).is_file())

    def test_resolve_render_params_avoids_overwriting_source(self):
        src = Path(self._tmp.name) / "src.mp4"
        job = RenderJob(
            clip_path=str(src),
            game_name="Test",
            clip_date="",
            clip_time="",
            game_icon_path="",
            output_file=str(src),
            settings=RenderJobSettings(
                quality_text="Direct Copy (Lossless, 180p)",
                fps_text="30 FPS (Original)",
                save_dir=str(src.parent),
                output_basename="src",
                container_format="MP4",
                source_video_codec="h264",
                source_audio_codec="aac",
            ),
        )
        params = resolve_render_params(job, str(_FFMPEG))
        self.assertIsNotNone(params)
        self.assertNotEqual(
            os.path.normcase(os.path.abspath(params.output_file)),
            os.path.normcase(os.path.abspath(src)),
        )

    def test_rendered_context_menu_wires_queue_hover_peek(self):
        QApplication.instance() or QApplication([])

        class _FakeCard:
            def __init__(self):
                self.blink_states = []

            def set_context_blink(self, blinking: bool) -> None:
                self.blink_states.append(bool(blinking))

        class _HoverHost(RenderedLibraryMixin, LibraryMixin):
            def __init__(self):
                self.peek_calls = []
                self.clear_calls = 0
                self._media_context_cards = []
                self._library_context_card_keys = []

            def add_clip_to_render_queue(self, *_a, **_k):
                return None

            def _lookup_rendered_source_meta(self, *_a, **_k):
                return {}

            def _is_valid_clip_path(self, *_a, **_k):
                return False

            def _peek_hover_queue_for_add(self, paths):
                self.peek_calls.append(list(paths))

            def _clear_hover_queue_add_peek(self):
                self.clear_calls += 1

        src = str(self.mp4)
        host = _HoverHost()
        card = _FakeCard()
        host._media_context_cards = [card]
        menu = QMenu()
        host._populate_rendered_context_menu(menu, [src])

        add_action = host._library_menu_queue_action
        self.assertIsNotNone(add_action)
        self.assertEqual(add_action.data(), "add_to_queue")
        self.assertEqual(host._library_menu_queue_paths, [src])

        menu.hovered.emit(add_action)
        self.assertEqual(host.peek_calls, [[src]])
        self.assertEqual(card.blink_states[-1], True)

        other = next(a for a in menu.actions() if a is not add_action and not a.isSeparator())
        menu.hovered.emit(other)
        self.assertEqual(host.clear_calls, 1)
        self.assertEqual(card.blink_states[-1], False)

        menu.aboutToHide.emit()
        self.assertIsNone(host._library_menu_queue_action)
        self.assertIsNone(host._library_menu_queue_paths)
        self.assertEqual(host.clear_calls, 2)

    def test_file_render_meta_uses_locale_date_and_time_format(self):
        from datetime import datetime
        from steempeg.infra import locale_time

        src = Path(self._tmp.name) / "meta_date_test.mp4"
        src.write_bytes(b"mp4")
        stamp = datetime(2026, 12, 26, 22, 55, 0)
        os.utime(src, (stamp.timestamp(), stamp.timestamp()))

        host = SimpleNamespace()
        try:
            locale_time.configure_display_time(
                {"date_format": "system", "clock_format": "12", "display_timezone": "system"}
            )
            meta_12 = _file_render_meta(host, str(src))
            self.assertEqual(meta_12["clip_date"], locale_time.format_clip_date(stamp))
            self.assertEqual(meta_12["clip_time"], locale_time.format_clip_time(stamp))
            self.assertNotEqual(meta_12["clip_date"], "2026-12-26")
            self.assertIn("PM", meta_12["clip_time"])

            locale_time.configure_display_time(
                {"date_format": "eu", "clock_format": "24", "display_timezone": "system"}
            )
            meta_24 = _file_render_meta(host, str(src))
            self.assertEqual(meta_24["clip_date"], "26.12.2026")
            self.assertEqual(meta_24["clip_time"], "22:55")
        finally:
            locale_time.configure_display_time({})

    def test_should_show_render_dock_on_idle_clips_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _make_render_harness(tmp, active_file=None)
            h._library_panel_mode = "clips"
            h._has_active_raw_clip = lambda: False
            h._is_previewing_rendered_media = lambda: False
            self.assertTrue(h._should_show_render_dock())

            h._library_panel_mode = "rendered"
            self.assertFalse(h._should_show_render_dock())

            h._library_panel_mode = "screenshots"
            self.assertFalse(h._should_show_render_dock())

    def test_rendered_file_source_export_preview_uses_rendered_poster_cache(self):
        from PySide6.QtGui import QImage

        from steempeg.core.clip_thumbnails import resolve_clip_thumbnail_ui_safe
        from steempeg.core.rendered_media import poster_cache_path
        from steempeg.ui.render_result_widgets import ExportResultCard

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir()
            src = Path(tmp) / "clip_730_20261126_193836_rendered.mp4"
            src.write_bytes(b"mp4")
            out = Path(tmp) / "clip_730_20261126_193836_rendered_rendered.mp4"
            out.write_bytes(b"mp4-out")

            poster = Path(poster_cache_path(str(cache_dir), str(src)))
            img = QImage(64, 36, QImage.Format.Format_RGB32)
            img.fill(0xFF336699)
            self.assertTrue(img.save(str(poster), "JPG"))

            resolved = resolve_clip_thumbnail_ui_safe(str(src), str(cache_dir))
            self.assertEqual(os.path.normpath(resolved), os.path.normpath(str(poster)))

            job = RenderJob(
                clip_path=str(src),
                game_name="Counter-Strike 2",
                clip_date="31 December 2026",
                clip_time="03:41",
                game_icon_path="",
                settings=RenderJobSettings(),
                output_file=str(out),
            )
            card = ExportResultCard(job, output_file=str(out), cache_dir=str(cache_dir))
            try:
                self.assertFalse(card.preview.pixmap.isNull())
            finally:
                card.deleteLater()

            # Also verify fallback to output_file's rendered poster when clip_path has none.
            other_src = Path(tmp) / "missing_poster.mp4"
            other_src.write_bytes(b"mp4")
            out_poster = Path(poster_cache_path(str(cache_dir), str(out)))
            self.assertTrue(img.save(str(out_poster), "JPG"))
            job2 = RenderJob(
                clip_path=str(other_src),
                game_name="Counter-Strike 2",
                clip_date="31 December 2026",
                clip_time="03:41",
                game_icon_path="",
                settings=RenderJobSettings(),
                output_file=str(out),
            )
            card2 = ExportResultCard(job2, output_file=str(out), cache_dir=str(cache_dir))
            try:
                self.assertFalse(card2.preview.pixmap.isNull())
            finally:
                card2.deleteLater()

    def test_apply_rendered_sorting_preserves_selection_border_across_reorder(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QComboBox, QListWidget, QTableWidget, QTableWidgetItem

        from steempeg.ui.library.rendered_videos_controller import RenderedVideosMixin

        QApplication.instance() or QApplication([])

        class _RenderedSortStub(RenderedVideosMixin):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            old_file = Path(tmp) / "old.mp4"
            new_file = Path(tmp) / "new.mp4"
            old_file.write_bytes(b"old")
            new_file.write_bytes(b"new")

            stub = _RenderedSortStub()
            stub._library_panel_mode = "rendered"
            stub._rendered_media_path = str(old_file)
            stub._rendered_viewport_lazy = False
            stub._rendered_card_size = None
            stub.combo_sort = QComboBox()
            stub.combo_sort.addItem("Default")
            stub.combo_sort.setCurrentIndex(0)
            stub.table_rendered = QTableWidget(0, 4)
            stub.grid_rendered = QListWidget()
            stub._sync_library_selection_jumps = lambda: None
            stub.sync_clip_card_edge_roles = lambda: None
            stub._schedule_rendered_viewport_refresh = lambda *_a, **_kw: None
            stub._schedule_rendered_idle_fill = lambda *_a, **_kw: None
            stub._stop_rendered_idle_fill = lambda: None

            def _add_row(fpath: Path, mtime: float):
                r = stub.table_rendered.rowCount()
                stub.table_rendered.insertRow(r)
                t0 = QTableWidgetItem(fpath.name)
                t0.setData(Qt.ItemDataRole.UserRole, str(fpath))
                t1 = QTableWidgetItem("MP4")
                t2 = QTableWidgetItem("date")
                t2.setData(Qt.ItemDataRole.UserRole, mtime)
                t3 = QTableWidgetItem("1 MB")
                for col, item in enumerate((t0, t1, t2, t3)):
                    stub.table_rendered.setItem(r, col, item)

            _add_row(old_file, 100.0)
            stub.table_rendered.selectRow(0)
            stub.table_rendered.setCurrentCell(0, 0)
            # Newer export appended at bottom.
            _add_row(new_file, 200.0)

            stub.apply_rendered_sorting()

            # Newest moved to row 0, selected old file moved to row 1 and stayed selected.
            self.assertEqual(
                stub.table_rendered.item(0, 0).data(Qt.ItemDataRole.UserRole),
                str(new_file),
            )
            self.assertEqual(
                stub.table_rendered.item(1, 0).data(Qt.ItemDataRole.UserRole),
                str(old_file),
            )
            selected_rows = {idx.row() for idx in stub.table_rendered.selectionModel().selectedRows()}
            self.assertEqual(selected_rows, {1})
            self.assertFalse(stub.grid_rendered.item(0).isSelected())
            self.assertTrue(stub.grid_rendered.item(1).isSelected())

            # Lazy-materialized card picks up item.isSelected().
            card = stub._materialize_rendered_grid_item(stub.grid_rendered.item(1))
            self.assertIsNotNone(card)
            self.assertTrue(card._selected)

            stub.grid_rendered.close()
            stub.table_rendered.close()
            stub.combo_sort.close()


if __name__ == "__main__":
    unittest.main()
