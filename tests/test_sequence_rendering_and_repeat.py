"""Tests for per-segment Always Repeat (Multi-Trim) and Sequence Rendering (SR, PRO)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from steempeg.core.trim_model import (
    EXPORT_MODE_JOINED,
    EXPORT_MODE_SEPARATE,
    TrimModel,
    apply_snapshot_to_settings,
    snapshot_from_dict,
    snapshot_from_settings,
)
from steempeg.core.trim_preview import MultiTrimPreviewController
from steempeg.render.export_presets import apply_preset_to_job
from steempeg.render.multi_trim import (
    build_multi_trim_filter_complex,
    normalize_sequence_ranges,
    probe_media_streams,
    separate_clip_output_path,
    slice_ranges_for_mpds,
)
from steempeg.render.queue import RenderJob, RenderJobSettings, settings_from_dict, settings_to_dict
from steempeg.render.queue_display import format_job_trim, format_job_trim_details
from steempeg.render.smart_renderer import export_original_trimmed
from steempeg.ui.player.controls.timeline import TimelineCanvas
from steempeg.ui.player.trim_controller import TrimStateController
from steempeg.ui.preset_compat import preset_settings_for_plan
from steempeg.ui.render_job_builder import resolve_render_params
from steempeg.ui.render_thread import RenderThread
from steempeg.ui.trim_advanced_dialog import TrimAdvancedDialog

REPO_ROOT = Path(__file__).resolve().parent.parent
FFMPEG_EXE = REPO_ROOT / "bin" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
FFPROBE_EXE = REPO_ROOT / "bin" / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_synthetic_mp4(path: Path, duration_sec: float = 8.0) -> None:
    cmd = [
        str(FFMPEG_EXE),
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size=320x180:rate=30:duration={duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "30",
        "-keyint_min",
        "30",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        str(path),
    ]
    subprocess.run(cmd, check=True)


class SequenceModelTests(unittest.TestCase):
    def test_sequence_operations_undo_redo_and_serialization(self) -> None:
        model = TrimModel(duration_ms=30_000)
        seg_a = model.add_segment(1000, 4000)
        seg_b = model.add_segment(8000, 12000)
        self.assertIsNotNone(seg_a)
        self.assertIsNotNone(seg_b)
        assert seg_a and seg_b

        self.assertEqual(model.sequence, (seg_a.id, seg_b.id))
        self.assertFalse(model.has_custom_sequence)

        # Reorder to [B, A]
        self.assertTrue(model.move_sequence_item(1, -1))
        self.assertEqual(model.sequence, (seg_b.id, seg_a.id))
        self.assertTrue(model.has_custom_sequence)

        # Duplicate step 0 -> [B, B, A]
        self.assertTrue(model.duplicate_sequence_item(0))
        self.assertEqual(model.sequence, (seg_b.id, seg_b.id, seg_a.id))
        self.assertEqual(model.snapshot.sequence_positions_for(seg_b.id), (1, 2))
        self.assertEqual(model.snapshot.sequence_positions_for(seg_a.id), (3,))

        # Separate export mode
        self.assertTrue(model.set_export_mode(EXPORT_MODE_SEPARATE))
        self.assertEqual(model.export_mode, EXPORT_MODE_SEPARATE)

        # Round-trip through dict and RenderJobSettings
        payload = model.to_dict()
        restored = snapshot_from_dict(payload, duration_ms=30_000)
        self.assertEqual(restored.sequence, (seg_b.id, seg_b.id, seg_a.id))
        self.assertEqual(restored.export_mode, EXPORT_MODE_SEPARATE)

        settings = RenderJobSettings()
        apply_snapshot_to_settings(settings, model.snapshot)
        reloaded = settings_from_dict(settings_to_dict(settings))
        self.assertEqual(reloaded.trim_export_mode, EXPORT_MODE_SEPARATE)
        self.assertEqual(snapshot_from_settings(reloaded).sequence, (seg_b.id, seg_b.id, seg_a.id))

        # Apply preset keeps trim_export_mode and trim_sequence
        job = RenderJob(
            clip_path="C:/clip",
            game_name="Game",
            clip_date="",
            clip_time="",
            game_icon_path="",
            settings=reloaded,
        )
        apply_preset_to_job(job, RenderJobSettings(quality_text="720p"))
        self.assertEqual(job.settings.trim_export_mode, EXPORT_MODE_SEPARATE)
        self.assertEqual(job.settings.trim_sequence, [seg_b.id, seg_b.id, seg_a.id])
        self.assertIn("separate", format_job_trim(job.settings))
        self.assertIn("(1)", format_job_trim_details(job.settings))

        # Undo export mode, duplicate, and reorder
        self.assertTrue(model.undo())
        self.assertEqual(model.export_mode, EXPORT_MODE_JOINED)
        self.assertTrue(model.undo())
        self.assertEqual(model.sequence, (seg_b.id, seg_a.id))
        self.assertTrue(model.undo())
        self.assertEqual(model.sequence, (seg_a.id, seg_b.id))


class SequencePreviewTests(unittest.TestCase):
    def test_preview_reordered_and_repeated_sequence(self) -> None:
        model = TrimModel(duration_ms=30_000)
        seg_a = model.add_segment(1000, 3000)
        seg_b = model.add_segment(8000, 10000)
        assert seg_a and seg_b
        model.set_sequence([seg_b.id, seg_a.id, seg_b.id])
        ordered = model.snapshot.ordered_segments()

        ctrl = MultiTrimPreviewController()
        # Start inside step 0 (seg_b: 8000..10000)
        ctrl.notify_restart_preview(8000.0, 0, now=1.0)
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=8000.0,
                segments=ordered,
                is_playing=True,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=1.1,
            ).kind,
            "none",
        )
        # End of step 0 -> jumps BACK to step 1 (seg_a: 1000)
        act = ctrl.evaluate(
            pos_ms=9990.0,
            segments=ordered,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.2,
        )
        self.assertEqual((act.kind, act.target_ms), ("seek", 1000.0))
        ctrl.evaluate(
            pos_ms=1000.0,
            segments=ordered,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.3,
        )
        # End of step 1 -> jumps to step 2 (seg_b: 8000)
        act = ctrl.evaluate(
            pos_ms=2990.0,
            segments=ordered,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.4,
        )
        self.assertEqual((act.kind, act.target_ms), ("seek", 8000.0))
        # Arrive at step 2 (seg_b) — must NOT jump back to step 0
        ctrl.evaluate(
            pos_ms=8000.0,
            segments=ordered,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.5,
        )
        self.assertEqual(ctrl.current_segment_index, 2)
        # End of step 2 -> wraps back to step 0 (seg_b: 8000)
        act = ctrl.evaluate(
            pos_ms=9990.0,
            segments=ordered,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.6,
        )
        self.assertEqual((act.kind, act.target_ms), ("seek", 8000.0))


class PerSegmentRepeatTimelineTests(unittest.TestCase):
    def test_per_segment_repeat_bounds_menu_and_removal(self) -> None:
        _ensure_qapp()
        canvas = TimelineCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.multi_trim_enabled = True
        canvas.set_duration(30_000)
        seg_a = canvas.trim_controller.add_segment(1000, 4000)
        seg_b = canvas.trim_controller.add_segment(10000, 14000)
        assert seg_a and seg_b

        canvas.set_repeat_clip("C:/clip_test")
        canvas.set_repeat_enabled(True, segment_id=seg_b.id)
        self.assertEqual(canvas.repeat_bounds, (10000, 14000))
        self.assertEqual(canvas._clamp_playhead(2000), 10000.0)
        self.assertEqual(canvas._clamp_playhead(20000), 14000.0)

        # Menu inside seg_a offers Stop repeating, All Trims, and This Trim (#1)
        _menu, amap = canvas.build_track_context_menu(2000.0)
        self.assertIn("repeat_stop", amap)
        self.assertIn("repeat_all", amap)
        self.assertIn("repeat_seg", amap)
        self.assertEqual(amap["repeat_seg"][1], seg_a.id)

        # Deleting the repeated segment cleanly turns repeat off
        canvas.trim_controller.remove_segment(seg_b.id)
        self.assertFalse(canvas.repeat_enabled)
        self.assertIsNone(canvas.repeat_segment_id)


class ProDowngradeSequenceTests(unittest.TestCase):
    def test_non_pro_strips_custom_sequence_and_separate_without_mutating_saved(self) -> None:
        app = SimpleNamespace(_steempeg_pro_enabled=False, ui=None, load_user_settings=lambda: {})
        settings = RenderJobSettings(
            is_trim_mode=True,
            trim_ranges=[
                {"id": "a", "start_ms": 1000, "end_ms": 3000, "color": "#ffcc00"},
                {"id": "b", "start_ms": 5000, "end_ms": 7000, "color": "#2dd4bf"},
            ],
            trim_sequence=["b", "a", "b"],
            trim_export_mode=EXPORT_MODE_SEPARATE,
        )
        effective = preset_settings_for_plan(app, settings, "Custom")
        self.assertEqual(effective.trim_sequence, [])
        self.assertEqual(effective.trim_export_mode, EXPORT_MODE_JOINED)
        # Original saved job settings stay untouched.
        self.assertEqual(settings.trim_sequence, ["b", "a", "b"])
        self.assertEqual(settings.trim_export_mode, EXPORT_MODE_SEPARATE)


class TrimAdvancedSequenceUiTests(unittest.TestCase):
    def test_sequence_panel_pro_on_and_off(self) -> None:
        _ensure_qapp()
        ctrl = TrimStateController(duration_ms=30_000)
        seg_a = ctrl.add_segment(1000, 3000)
        seg_b = ctrl.add_segment(8000, 11000)
        assert seg_a and seg_b

        app_off = SimpleNamespace(_steempeg_pro_enabled=False, custom_timeline=None)
        dlg_off = TrimAdvancedDialog(ctrl, app=app_off)
        self.addCleanup(dlg_off.close)
        self.assertTrue(dlg_off._seq_frame.isHidden())
        self.assertTrue(dlg_off._seq_pro_body.isHidden())
        self.assertFalse(hasattr(dlg_off, "_lbl_seq_locked"))

        app_on = SimpleNamespace(_steempeg_pro_enabled=True, custom_timeline=None)
        dlg_on = TrimAdvancedDialog(ctrl, app=app_on)
        self.addCleanup(dlg_on.close)
        self.assertFalse(dlg_on._seq_frame.isHidden())
        self.assertFalse(dlg_on._seq_pro_body.isHidden())
        self.assertEqual(dlg_on._seq_list.count(), 2)
        dlg_on._seq_list.setCurrentRow(1)
        dlg_on._on_seq_move(-1)
        self.assertEqual(ctrl.sequence, (seg_b.id, seg_a.id))
        dlg_on._on_seq_duplicate()
        self.assertEqual(ctrl.sequence, (seg_b.id, seg_b.id, seg_a.id))
        from PySide6.QtCore import Qt

        self.assertEqual(dlg_on._table.item(1, 0).text(), "Trim #2")
        self.assertEqual(dlg_on._table.item(0, 0).text(), "Trim #1")
        self.assertEqual(
            [dlg_on._seq_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)],
            [seg_b.id, seg_b.id, seg_a.id],
        )


class SequenceExportHelpersAndFfmpegTests(unittest.TestCase):
    def test_sequence_helpers_preserve_order_and_repeats(self) -> None:
        raw = [(5.0, 6.5), (1.0, 2.5), (5.0, 6.5)]
        self.assertEqual(normalize_sequence_ranges(raw), raw)
        graph, maps = build_multi_trim_filter_complex(
            [(1.0, 2.5)], has_audio=True, audio_only=False, preserve_order=True
        )
        self.assertNotIn("concat=", graph)
        self.assertEqual(maps, ["-map", "[v0]", "-map", "[a0]"])
        self.assertEqual(
            separate_clip_output_path("C:/out/video.mp4", 2, 3),
            "C:/out/video_part02.mp4",
        )
        with mock.patch("steempeg.render.multi_trim._mpd_duration_seconds", return_value=10.0):
            runs = slice_ranges_for_mpds(
                ["p0.mpd", "p1.mpd"],
                [(12.0, 14.0), (2.0, 4.0), (15.0, 17.0)],
                preserve_order=True,
            )
            self.assertEqual(
                runs,
                [("p1.mpd", [(2.0, 4.0)]), ("p0.mpd", [(2.0, 4.0)]), ("p1.mpd", [(5.0, 7.0)])],
            )

    @unittest.skipUnless(FFMPEG_EXE.is_file() and FFPROBE_EXE.is_file(), "FFmpeg not available")
    def test_ffmpeg_joined_sequence_and_separate_clips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.mp4"
            _make_synthetic_mp4(src, duration_sec=8.0)

            seq_ranges = [(5.0, 6.5), (1.0, 2.5), (5.0, 6.5)]  # 4.5s total

            # 1) Direct Copy joined [B, A, B]
            out_copy = Path(tmp) / "seq_copy.mp4"
            export_original_trimmed(
                [str(src)],
                str(out_copy),
                str(FFMPEG_EXE),
                seq_ranges,
                repair_damage=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate="128k",
                run=lambda argv, **_kw: subprocess.run(
                    argv, check=True, capture_output=True, text=True
                ).stdout,
                progress=lambda _msg: None,
                check_cancelled=lambda: None,
            )
            info_copy = probe_media_streams(str(FFPROBE_EXE), str(out_copy))
            dur_copy = float((info_copy.get("format") or {}).get("duration") or 0.0)
            self.assertAlmostEqual(dur_copy, 4.5, delta=0.35)

            # 2) Separate clips export (re-encode path)
            out_sep = Path(tmp) / "sep.mp4"
            thread = RenderThread(
                [str(src)],
                "180p",
                str(out_sep),
                str(FFMPEG_EXE),
                tmp,
                "libx264",
                "1000k",
                "Original",
                False,
                False,
                "AAC",
                "128k",
                trim_ranges=[(5.0, 6.5), (1.0, 2.5)],
                trim_export_mode=EXPORT_MODE_SEPARATE,
            )
            finished: list[tuple[bool, str, str]] = []
            thread.finished_signal.connect(lambda ok, err, out: finished.append((ok, err, out)))
            thread.run()
            self.assertEqual(len(finished), 1)
            self.assertTrue(finished[0][0], finished[0][1])
            self.assertEqual(len(thread.produced_output_files), 2)
            for out_file in thread.produced_output_files:
                self.assertTrue(os.path.isfile(out_file))
                info = probe_media_streams(str(FFPROBE_EXE), out_file)
                dur = float((info.get("format") or {}).get("duration") or 0.0)
                self.assertAlmostEqual(dur, 1.5, delta=0.25)

            # 3) Single-step custom sequence resolves segment #2 bounds
            s = RenderJobSettings(
                quality_text="180p",
                fps_text="Original",
                bitrate_text="1.0 Mbps",
                save_dir=tmp,
                output_basename="single_step",
                is_trim_mode=True,
                trim_ranges=[
                    {"id": "a", "start_ms": 1000, "end_ms": 2500, "color": "#ffcc00"},
                    {"id": "b", "start_ms": 5000, "end_ms": 6500, "color": "#2dd4bf"},
                ],
                trim_sequence=["b"],
                trim_export_mode=EXPORT_MODE_JOINED,
            )
            job = RenderJob(
                clip_path=str(src),
                game_name="Test",
                clip_date="",
                clip_time="",
                game_icon_path="",
                settings=s,
            )
            params = resolve_render_params(job, str(FFMPEG_EXE))
            self.assertIsNotNone(params)
            assert params is not None
            self.assertAlmostEqual(params.trim_start_sec, 5.0, places=3)
            self.assertAlmostEqual(params.trim_duration_sec, 1.5, places=3)


if __name__ == "__main__":
    unittest.main()
