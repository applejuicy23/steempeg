"""Tests for Smart Renderer GPU encoder selection, repair span cap, and pause handling."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import deque
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steempeg.render.smart_renderer import repair_original_export
from steempeg.ui.render_thread import RenderThread, _copy_timeline_ok


def _synthetic_packets(count: int = 120, fps: int = 10) -> list[dict]:
    # time_base = 1/1000, step = 100ms, keyframe every 20 packets (2s)
    packets = []
    for i in range(count):
        pts = i * 100
        packets.append({
            "pts": pts,
            "dts": pts,
            "flags": "K__" if i % 20 == 0 else "___",
        })
    return packets


class SmartRendererPerfTest(unittest.TestCase):
    def test_one_pass_copy_requires_consistent_clocks(self) -> None:
        video = {"start_time": "0.033", "duration": "182.854"}
        audio = {"start_time": "0.040", "duration": "182.891"}
        info = {"video": video, "audio": audio, "format": {"duration": "182.897"}}
        self.assertTrue(_copy_timeline_ok(info, 183))
        self.assertTrue(_copy_timeline_ok(dict(info, audio=None), 183))
        # Real Steam AAC chunk tail (~0.21s past video) passes single-pass check.
        steam_cs2 = {
            "video": {"start_time": "0.033366", "duration": "1006.489261"},
            "audio": {"start_time": "0.100646", "duration": "1006.634667"},
            "format": {"duration": "1006.701947"},
        }
        self.assertTrue(_copy_timeline_ok(steam_cs2, 1008))
        # Excess A/V end divergence (> 0.6s) or bogus container duration (> 0.1s) must still remux.
        self.assertFalse(
            _copy_timeline_ok(
                dict(steam_cs2, audio={"start_time": "0.100646", "duration": "1008.600"}),
                1008,
            )
        )
        self.assertFalse(_copy_timeline_ok(dict(info, format={"duration": "183.15"}), 183))
        self.assertFalse(_copy_timeline_ok(info, 18))
        self.assertFalse(_copy_timeline_ok(dict(info, format={"duration": "1082"}), 183))
        self.assertFalse(_copy_timeline_ok(dict(info, audio=dict(audio, start_time="4")), 183))
        self.assertFalse(_copy_timeline_ok(dict(info, video=dict(video, duration="N/A")), 183))

    def test_healthy_full_dash_export_copies_once_without_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "session.mpd"
            src.write_text('<MPD mediaPresentationDuration="PT10S"/>', encoding="utf-8")
            out = Path(tmp) / "out.mp4"
            rt = RenderThread(
                [str(src)], "Original", str(out), "ffmpeg", tmp, "hevc_nvenc",
                "12M", "Original", False, False, "Copy", "192k",
            )
            results = []
            rt.finished_signal.connect(lambda ok, err, path: results.append((ok, err, path)))

            def copy_part(cmd, **kwargs):
                self.assertIn("-c copy", cmd)
                self.assertNotIn("-shortest", cmd)
                Path(kwargs["temp_mp4"]).write_bytes(b"mp4")

            info = {"video": {"start_time": "0", "duration": "10"}, "format": {"duration": "10"}}
            with (
                patch.object(rt, "_run_encoded_part", side_effect=copy_part) as copy,
                patch.object(rt, "_start_ffmpeg", side_effect=AssertionError("extra remux")),
                patch("steempeg.ui.render_thread.probe_media_streams", return_value=info),
            ):
                rt.run()
            self.assertEqual(results, [(True, "", str(out))])
            self.assertEqual(out.read_bytes(), b"mp4")
            self.assertEqual(rt.copy_durations, (10.0, 10.0, 10.0))
            copy.assert_called_once()

    def test_completed_copy_reuses_durations_but_still_checks_expected_length(self) -> None:
        from steempeg.core.rendered_health import assess_rendered_health

        with tempfile.TemporaryDirectory() as tmp, patch(
            "steempeg.core.rendered_health.probe_stream_and_format_durations"
        ) as probe:
            path = Path(tmp) / "output.mp4"
            path.write_bytes(b"mp4")
            result = assess_rendered_health(
                str(path), expected_duration_sec=300.0, measured_durations=(30.0, 30.0),
            )
            probe.assert_not_called()
            self.assertEqual(result.report.level.value, "degraded")

    def test_strict_decode_cache_requires_identical_content_and_success(self) -> None:
        from steempeg.render import original_cut as cut

        payload = b"good"
        checks = []

        def run(cmd):
            if "-err_detect" in cmd:
                checks.append(payload)
                return "bad bitstream" if payload == b"bad!" else ""
            Path(cmd[-1]).write_bytes(payload)
            return ""

        with tempfile.TemporaryDirectory() as tmp, patch.object(cut, "_CLEAN_SPANS", deque()):
            work = Path(tmp)
            target = work / "body.ts"

            def verify():
                return cut._check_decode_span(
                    "ffmpeg", work / "source.mp4", 0, Fraction(0), Fraction(2),
                    Fraction(1, 90000), run, lambda: None, probe_dir=work, keep_probe_ts=target,
                )

            self.assertTrue(verify())
            target.unlink()
            self.assertTrue(verify())
            self.assertEqual(target.read_bytes(), payload)
            payload = b"bad!"
            self.assertFalse(verify())
            self.assertFalse(verify())
            self.assertEqual(checks, [b"good", b"bad!", b"bad!"])

    def test_codec_probe_does_not_dump_video_payload(self) -> None:
        from steempeg.render.multi_trim import probe_video_packets

        def run(cmd):
            self.assertNotIn("-show_data", cmd)
            self.assertIn("-show_data_hash", cmd)
            return json.dumps({
                "streams": [{"duration": "1.0", "extradata_hash": "SHA256:abc"}],
                "packets": [{"pts": 0, "dts": 0, "duration": 90000}],
            })

        result = probe_video_packets("ffprobe", "part.mp4", run=run, include_extradata=True)
        self.assertEqual(result["extradata_hash"], "SHA256:abc")
        self.assertEqual(result["packets"], 1)

    def test_trim_normalizes_dash_jump_before_seeking_even_with_repair_disabled(self) -> None:
        from steempeg.render import smart_renderer as sr

        calls = []

        def stop_after_stage(cmd, **kwargs):
            calls.append(cmd)
            raise RuntimeError("stop after stage")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sr, "_resolve_executable", side_effect=str),
            patch.object(sr, "initial_decode_timeline_jump", return_value=947.0),
        ):
            src = Path(tmp) / "session.mpd"
            src.write_text("<MPD/>", encoding="utf-8")
            with self.assertRaisesRegex(sr.OriginalExportError, "stop after stage"):
                sr.export_original_trimmed(
                    [src], Path(tmp) / "out.mp4", "ffmpeg", [(40, 50)],
                    repair_damage=False, mute_audio=False, audio_format="AAC",
                    audio_bitrate="192k", run=stop_after_stage, progress=lambda _: None,
                    check_cancelled=lambda: None,
                )
        self.assertEqual(len(calls), 1)
        self.assertIn("-bsf:v", calls[0])
        self.assertIn("copy", calls[0])
        self.assertNotIn("-ss", calls[0])
        self.assertNotIn("-shortest", calls[0])

    def _run_mocked_repair(
        self,
        *,
        preferred_encoder: str,
        jump: float = 37.285,
        fail_hw: bool = False,
    ) -> list[list[str]]:
        packets = _synthetic_packets(120)
        probe_payload = {
            "streams": [{
                "codec_name": "hevc",
                "profile": "Main",
                "pix_fmt": "yuv420p",
                "time_base": "1/1000",
            }],
            "packets": packets,
            "format": {"duration": "12.0"},
        }
        verify_payload = {
            "packets": [{"dts": p["dts"]} for p in packets],
            "format": {"duration": "12.0"},
        }
        seen_cmds: list[list[str]] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ffmpeg_bin = root / "ffmpeg"
            ffprobe_bin = root / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            ffmpeg_bin.write_text("", encoding="utf-8")
            ffprobe_bin.write_text("", encoding="utf-8")
            src = root / "session.mpd"
            src.write_text("<MPD/>", encoding="utf-8")
            out = root / "out.mp4"

            def fake_run(argv, *, env=None, on_frame=None, on_progress=None):
                cmd = [str(x) for x in argv]
                seen_cmds.append(cmd)
                exe = Path(cmd[0]).stem
                if exe == "ffprobe":
                    if "packet=dts:format=duration" in cmd:
                        return json.dumps(verify_payload)
                    return json.dumps(probe_payload)

                if "-f" in cmd and cmd[cmd.index("-f") + 1] == "null":
                    return ""

                target = Path(cmd[-1])
                if target.name == "head.ts" and fail_hw and "hevc_nvenc" in cmd:
                    raise RuntimeError("NVENC unavailable")
                target.write_bytes(b"mock")
                return ""

            repair_original_export(
                str(src),
                str(out),
                str(ffmpeg_bin),
                jump,
                mute_audio=False,
                run=fake_run,
                progress=lambda _msg: None,
                check_cancelled=lambda: None,
                preferred_encoder=preferred_encoder,
            )
            self.assertTrue(out.is_file())
        return seen_cmds

    def test_repair_uses_nvenc_and_caps_span_at_six_seconds(self) -> None:
        cmds = self._run_mocked_repair(preferred_encoder="hevc_nvenc", jump=37.285)
        stage = next(c for c in cmds if Path(c[-1]).name == "source.mp4" and "-bsf:v" in c)
        self.assertNotIn("-shortest", stage)
        head_cmds = [c for c in cmds if Path(c[-1]).name == "head.ts"]
        self.assertEqual(len(head_cmds), 1)
        self.assertIn("hevc_nvenc", head_cmds[0])
        vf_val = head_cmds[0][head_cmds[0].index("-vf") + 1]
        # 6.0s at 1/1000 time_base -> split_pts == 6000 (not 37285+)
        self.assertEqual(vf_val, "trim=end_pts=6000")

    def test_repair_falls_back_to_cpu_when_nvenc_fails(self) -> None:
        cmds = self._run_mocked_repair(
            preferred_encoder="hevc_nvenc", jump=37.285, fail_hw=True
        )
        head_cmds = [c for c in cmds if Path(c[-1]).name == "head.ts"]
        self.assertEqual(len(head_cmds), 2)
        self.assertIn("hevc_nvenc", head_cmds[0])
        self.assertIn("libx265", head_cmds[1])

    def test_toggle_pause_suspends_and_resumes_all_active_processes(self) -> None:
        class _FakeProc:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def poll(self):
                return None

        rt = RenderThread(
            mpd_paths=["dummy.mpd"],
            quality_text="Original",
            output_file="out.mp4",
            ffmpeg_exe="ffmpeg",
            save_dir=".",
            selected_encoder="hevc_nvenc",
            video_bitrate="12M",
            fps_text="Original",
            audio_only=False,
            mute_audio=False,
            audio_format="AAC",
            audio_bitrate_kbps=192,
        )
        p1, p2 = _FakeProc(101), _FakeProc(102)
        rt._active_processes = {p1, p2}
        rt._can_pause_process = True

        events: list[tuple[int, str]] = []

        class _FakePsutilProc:
            def __init__(self, pid: int) -> None:
                self._pid = pid

            def suspend(self) -> None:
                events.append((self._pid, "suspend"))

            def resume(self) -> None:
                events.append((self._pid, "resume"))

        with patch("steempeg.ui.render_thread.psutil.Process", side_effect=_FakePsutilProc):
            self.assertTrue(rt.toggle_pause())
            self.assertFalse(rt.toggle_pause())

        self.assertEqual(
            sorted(events),
            [(101, "resume"), (101, "suspend"), (102, "resume"), (102, "suspend")],
        )

    def test_paused_seconds_excludes_suspend_resume_overhead_and_closes_on_cancel(self) -> None:
        class _FakeProc:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def poll(self):
                return None

        rt = RenderThread(
            mpd_paths=["dummy.mpd"],
            quality_text="Original",
            output_file="out.mp4",
            ffmpeg_exe="ffmpeg",
            save_dir=".",
            selected_encoder="hevc_nvenc",
            video_bitrate="12M",
            fps_text="Original",
            audio_only=False,
            mute_audio=False,
            audio_format="AAC",
            audio_bitrate_kbps=192,
        )
        proc = _FakeProc(202)
        rt._active_processes = {proc}
        rt._can_pause_process = True

        # Clock sequence: pause_start=100, suspend takes +2s (still inside pause),
        # resume finishes at 112 (+12s paused), second pause at 130, cancel at 135 (+5s paused).
        clock = iter([100.0, 112.0, 130.0, 135.0])

        class _FakePsutilProc:
            def __init__(self, pid: int) -> None:
                self._pid = pid

            def suspend(self) -> None:
                pass

            def resume(self) -> None:
                pass

        with (
            patch("steempeg.ui.render_thread.psutil.Process", side_effect=_FakePsutilProc),
            patch("steempeg.ui.render_thread.time.monotonic", side_effect=lambda: next(clock)),
            patch.object(rt, "_kill_ffmpeg"),
        ):
            self.assertTrue(rt.toggle_pause())
            self.assertFalse(rt.toggle_pause())
            self.assertAlmostEqual(rt.paused_seconds(), 12.0)

            self.assertTrue(rt.toggle_pause())
            rt.cancel()
            self.assertAlmostEqual(rt.paused_seconds(), 17.0)

    def test_export_original_trimmed_runs_sequentially_on_caller_thread(self) -> None:
        import threading
        from unittest.mock import patch

        from steempeg.render import smart_renderer as sr
        from steempeg.render.original_cut import SegmentCutResult

        caller_tid = threading.get_ident()
        seen_cut_tids: list[int] = []
        seen_progress_tids: list[int] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            ffmpeg_bin = root / "ffmpeg"
            ffprobe_bin = root / "ffprobe"
            ffmpeg_bin.write_text("", encoding="utf-8")
            ffprobe_bin.write_text("", encoding="utf-8")
            src = root / "clip.mp4"
            src.write_bytes(b"mp4")
            out = root / "out.mp4"

            def fake_cut(**kwargs):
                seen_cut_tids.append(threading.get_ident())
                idx = int(kwargs["index"])
                part = Path(kwargs["work"]) / f"part_{idx}.ts"
                part.write_bytes(b"ts")
                cb = kwargs.get("on_progress")
                if cb is not None:
                    cb(0.5)
                    cb(1.0)
                return SegmentCutResult(
                    index=idx,
                    part_path=part,
                    mode="copied",
                    copied_frames=60,
                    edge_frames=0,
                    repaired_frames=0,
                    damaged_gops=0,
                    repaired_intervals=[],
                    part_probe={"packets": 60, "v_dur": 1.0, "codec_tag": "hev1"},
                )

            def fake_run(argv, *, env=None, on_frame=None, on_progress=None):
                cmd = [str(x) for x in argv]
                Path(cmd[-1]).write_bytes(b"joined")
                return ""

            def record_progress(_msg: str) -> None:
                seen_progress_tids.append(threading.get_ident())

            with (
                patch.object(sr, "_resolve_executable", side_effect=lambda p: str(p)),
                patch.object(sr, "slice_ranges_for_mpds", return_value=[(str(src), [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)])]),
                patch.object(sr, "_probe_original_source", return_value=({"codec_name": "hevc", "start_time": "0", "_format_start_time": "0"}, None, 10.0)),
                patch.object(sr, "cut_original_segment", side_effect=fake_cut),
                patch.object(sr, "validate_parts_for_stream_copy", return_value=(True, "", "hev1")),
                patch.object(sr, "verify_multi_trim_output", return_value={"packets": 180, "v_dur": 3.0, "av_diff_ms": 0.0, "seams_checked": 2}),
            ):
                sr.export_original_trimmed(
                    [str(src)],
                    str(out),
                    str(ffmpeg_bin),
                    [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)],
                    repair_damage=True,
                    mute_audio=True,
                    audio_format="AAC",
                    audio_bitrate="192k",
                    preferred_encoder="hevc_nvenc",
                    run=fake_run,
                    progress=record_progress,
                    check_cancelled=lambda: None,
                )

        self.assertEqual(seen_cut_tids, [caller_tid, caller_tid, caller_tid])
        self.assertTrue(seen_progress_tids)
        self.assertEqual(set(seen_progress_tids), {caller_tid})

    def test_nvdec_skips_noop_scale_cuda_at_native_resolution(self) -> None:
        from steempeg.render.gpu_decode import probe_nvdec_source, promote_nvdec_command

        cpu_cmd_1440 = (
            '"ffmpeg.exe" -i "in.mpd" -vf "scale=-2:min(ih\\,1440)" '
            '-preset p4 -c:v hevc_nvenc -b:v 22000k -y "out.mp4"'
        )
        promoted_noop = promote_nvdec_command(
            cpu_cmd_1440,
            ten_bit=False,
            color_suffix="-color_range pc",
            source_width=2560,
            source_height=1440,
        )
        self.assertIsNotNone(promoted_noop)
        self.assertNotIn("scale_cuda", promoted_noop)
        self.assertNotIn("-vf", promoted_noop)
        self.assertIn("-hwaccel cuda -hwaccel_output_format cuda", promoted_noop)
        self.assertIn("-color_range pc -y", promoted_noop)

        promoted_down = promote_nvdec_command(
            cpu_cmd_1440,
            ten_bit=False,
            color_suffix="",
            source_width=3840,
            source_height=2160,
        )
        self.assertIsNotNone(promoted_down)
        self.assertIn("scale_cuda=", promoted_down)

        promoted_10bit = promote_nvdec_command(
            cpu_cmd_1440,
            ten_bit=True,
            color_suffix="",
            source_width=2560,
            source_height=1440,
        )
        self.assertIsNotNone(promoted_10bit)
        self.assertIn("scale_cuda=", promoted_10bit)
        self.assertIn("p010le", promoted_10bit)

        fake_stdout = (
            "width=2560\nheight=1440\npix_fmt=yuvj420p\n"
            "color_range=pc\ncolor_space=bt709\n"
        )
        fake_proc = type("_P", (), {"returncode": 0, "stdout": fake_stdout, "stderr": ""})()
        with patch("steempeg.render.gpu_decode.subprocess.run", return_value=fake_proc):
            src = probe_nvdec_source("ffprobe.exe", "in.mpd")
        self.assertTrue(src.opens)
        self.assertEqual((src.width, src.height), (2560, 1440))

    def test_batch_thumbs_stop_and_defer_during_render(self) -> None:
        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.render_controller import RenderMixin

        class _FakeThread:
            def __init__(self, mpd_path: str, duration_sec: float) -> None:
                self.mpd_path = mpd_path
                self.duration_sec = duration_sec
                self._cancelled = False

            def isRunning(self) -> bool:
                return True

        class _Host(RenderMixin, PlayerMixin):
            def __init__(self, mpd_path: str) -> None:
                self._current_mpd_abs_path = mpd_path
                self._current_play_abs_path = mpd_path
                self._is_rendering = False
                self._queue_batch_active = False
                self.thumb_thread = _FakeThread(mpd_path, 1006.0)
                self.stopped_count = 0
                self.started_calls: list[tuple[str, float]] = []

            def load_user_settings(self) -> dict:
                return {}

            def _stop_timeline_thumb_batch(self) -> None:
                self.stopped_count += 1
                self.thumb_thread = None

        mpd = "/clips/clip_730/session_fixed.mpd"
        host = _Host(mpd)
        orig_start = PlayerMixin._start_timeline_thumb_batch

        # Wrap _start_timeline_thumb_batch so we see both deferral and post-render resume.
        def tracked_start(abs_path: str, duration_sec: float) -> None:
            if getattr(host, "_is_rendering", False) or getattr(host, "_queue_batch_active", False):
                orig_start(host, abs_path, duration_sec)
                return
            host.started_calls.append((abs_path, duration_sec))

        host._start_timeline_thumb_batch = tracked_start

        # 1. Starting render stops active Batch thumbs and stores deferred entry.
        host._apply_render_performance_prefs()
        self.assertEqual(host.stopped_count, 1)
        self.assertIsNone(host.thumb_thread)
        self.assertEqual(host._deferred_thumb_batch_after_render, (mpd, 1006.0))

        # 2. Any new batch thumb start while rendering is deferred, not launched.
        host._is_rendering = True
        new_mpd = "/clips/clip_other/session_fixed.mpd"
        host._current_mpd_abs_path = new_mpd
        host._current_play_abs_path = new_mpd
        host._start_timeline_thumb_batch(new_mpd, 200.0)
        self.assertEqual(host.started_calls, [])
        self.assertEqual(host.stopped_count, 2)
        self.assertEqual(host._deferred_thumb_batch_after_render, (new_mpd, 200.0))

        # 3. Once rendering ends, deferred batch resumes only for the currently active clip.
        host._is_rendering = False
        host._restore_render_performance_prefs()
        self.assertEqual(host.started_calls, [(new_mpd, 200.0)])
        self.assertIsNone(host._deferred_thumb_batch_after_render)

    def test_detect_dead_opening_cut_sec(self) -> None:
        import json
        from steempeg.ui.render_thread import _detect_dead_opening_cut_sec

        # Steam-style frozen opening: orphan keyframe at 0.067s, stall to 2.163s,
        # live video + audio starting around 2.334s, clean keyframe at 2.447s.
        frozen_packets = [
            {"pts_time": "0.066664", "dts_time": "0.000000", "flags": "K__"},
            {"pts_time": "2.163134", "dts_time": "0.033332", "flags": "K__"},
            {"pts_time": "2.380489", "dts_time": "2.380489", "flags": "___"},
            {"pts_time": "2.412416", "dts_time": "2.412416", "flags": "___"},
            {"pts_time": "2.446938", "dts_time": "2.412416", "flags": "K__"},
            {"pts_time": "2.462469", "dts_time": "2.462469", "flags": "___"},
            {"pts_time": "3.077621", "dts_time": "3.045055", "flags": "K__"},
        ]
        cut = _detect_dead_opening_cut_sec(
            "ffprobe",
            "part.mp4",
            0.066664,
            2.334146,
            run=lambda _argv: json.dumps({"packets": frozen_packets}),
        )
        self.assertIsNotNone(cut)
        self.assertAlmostEqual(cut, 2.447938, places=5)

        # Genuine continuous 60fps video with late audio -> None (keep silence padding).
        continuous_packets = [
            {"pts_time": f"{i / 60.0:.6f}", "dts_time": f"{i / 60.0:.6f}", "flags": "K__" if i % 60 == 0 else "___"}
            for i in range(200)
        ]
        self.assertIsNone(
            _detect_dead_opening_cut_sec(
                "ffprobe",
                "part.mp4",
                0.0,
                2.0,
                run=lambda _argv: json.dumps({"packets": continuous_packets}),
            )
        )

    def test_direct_copy_remux_cmd_modes(self) -> None:
        from steempeg.ui.render_thread import _build_direct_copy_remux_cmd

        # Early audio (audio starts 2.0s before video): lossless dual-input trim + -shortest.
        early_info = {
            "video": {"start_time": "2.000", "duration": "8.000"},
            "audio": {"start_time": "0.000", "duration": "10.000"},
        }
        cmd, mode = _build_direct_copy_remux_cmd(
            "ffmpeg", "in.mp4", "out.mp4", probe_info=early_info
        )
        self.assertEqual(mode, "trim_early_audio")
        self.assertIn("-itsoffset -2.000000", cmd)
        self.assertIn("-ss 2.000000", cmd)
        self.assertIn("-c copy -shortest", cmd)
        self.assertIn("-movflags +faststart", cmd)

        # Late audio with frozen Steam opening: trim cleanly at live keyframe.
        late_info = {
            "video": {"start_time": "0.066664", "duration": "66.0"},
            "audio": {"start_time": "2.334146", "duration": "63.7"},
        }
        cmd, mode = _build_direct_copy_remux_cmd(
            "ffmpeg",
            "in.mp4",
            "out.mp4",
            probe_info=late_info,
            dead_opening_cut_sec=2.447938,
        )
        self.assertEqual(mode, "trim_dead_opening")
        self.assertIn("-ss 2.447938", cmd)
        self.assertIn("-c copy -shortest", cmd)
        self.assertIn("-avoid_negative_ts make_zero -fflags +genpts", cmd)
        self.assertIn("-movflags +faststart", cmd)

        # Late audio (audio starts 2.0s after video): video stays copy, silence prepended via anullsrc+concat.
        late_info = {
            "video": {"start_time": "0.000", "duration": "8.000"},
            "audio": {"start_time": "2.000", "duration": "6.000"},
        }
        cmd, mode = _build_direct_copy_remux_cmd(
            "ffmpeg", "in.mkv", "out.mkv", probe_info=late_info, audio_format="Copy"
        )
        self.assertEqual(mode, "delay_late_audio")
        self.assertIn("-c:v copy", cmd)
        self.assertIn("anullsrc=channel_layout=stereo:sample_rate=48000", cmd)
        self.assertIn("concat=n=2:v=0:a=1[aout]", cmd)
        self.assertIn("-shortest", cmd)
        self.assertNotIn("-movflags +faststart", cmd)

        # Aligned starts / trailing audio only: plain -c copy -shortest.
        tail_info = {
            "video": {"start_time": "0.000", "duration": "5.000"},
            "audio": {"start_time": "0.020", "duration": "8.000"},
        }
        cmd, mode = _build_direct_copy_remux_cmd(
            "ffmpeg", "in.mp4", "out.mp4", probe_info=tail_info
        )
        self.assertEqual(mode, "copy_shortest")
        self.assertIn("-c copy -shortest", cmd)

        # Tightened trailing-audio threshold rejects >= 0.4s audio tail.
        self.assertFalse(
            _copy_timeline_ok(
                {
                    "video": {"start_time": "0.000", "duration": "10.000"},
                    "audio": {"start_time": "0.000", "duration": "10.450"},
                    "format": {"duration": "10.450"},
                },
                10.0,
            )
        )

    def test_direct_copy_av_alignment_end_to_end(self) -> None:
        import shlex
        import shutil
        import subprocess
        from steempeg.render.multi_trim import probe_media_streams
        from steempeg.ui.render_thread import _build_direct_copy_remux_cmd

        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe not available")

        def _run_cmd(cmd_str: str) -> None:
            args = [part.strip('"') for part in shlex.split(cmd_str, posix=(os.name != "nt"))]
            subprocess.run(args, check=True, timeout=15)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1) Early audio: video starts at 2.0s (dur 4s), audio starts at 0.0s (dur 6s).
            early_src = root / "early.mkv"
            early_out = root / "early_out.mp4"
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-v", "error",
                    "-itsoffset", "2.0", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:d=4",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:d=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", str(early_src),
                ],
                check=True,
            )
            info = probe_media_streams(ffprobe, str(early_src))
            cmd, mode = _build_direct_copy_remux_cmd(
                ffmpeg, str(early_src).replace("\\", "/"), str(early_out).replace("\\", "/"), probe_info=info
            )
            self.assertEqual(mode, "trim_early_audio")
            _run_cmd(cmd)
            out_info = probe_media_streams(ffprobe, str(early_out))
            self.assertLessEqual(abs(float(out_info["video"]["start_time"]) - float(out_info["audio"]["start_time"])), 0.1)
            self.assertLessEqual(abs(float(out_info["audio"]["duration"]) - float(out_info["video"]["duration"])), 0.25)

            # 2) Late audio: video starts at 0.0s (dur 4s), audio starts at 2.0s (dur 2s).
            late_src = root / "late.mkv"
            late_out = root / "late_out.mp4"
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:d=4",
                    "-itsoffset", "2.0", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", str(late_src),
                ],
                check=True,
            )
            info = probe_media_streams(ffprobe, str(late_src))
            cmd, mode = _build_direct_copy_remux_cmd(
                ffmpeg, str(late_src).replace("\\", "/"), str(late_out).replace("\\", "/"), probe_info=info
            )
            self.assertEqual(mode, "delay_late_audio")
            _run_cmd(cmd)
            out_info = probe_media_streams(ffprobe, str(late_out))
            self.assertLessEqual(abs(float(out_info["video"]["start_time"]) - float(out_info["audio"]["start_time"])), 0.1)
            self.assertLessEqual(abs(float(out_info["audio"]["duration"]) - float(out_info["video"]["duration"])), 0.25)

            # 3) Trailing audio: video 3s, audio 6s -> -shortest trims audio to ~3s.
            tail_src = root / "tail.mkv"
            tail_out = root / "tail_out.mp4"
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:d=3",
                    "-f", "lavfi", "-i", "sine=f=440:r=48000:d=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", str(tail_src),
                ],
                check=True,
            )
            info = probe_media_streams(ffprobe, str(tail_src))
            cmd, mode = _build_direct_copy_remux_cmd(
                ffmpeg, str(tail_src).replace("\\", "/"), str(tail_out).replace("\\", "/"), probe_info=info
            )
            self.assertEqual(mode, "copy_shortest")
            _run_cmd(cmd)
            out_info = probe_media_streams(ffprobe, str(tail_out))
            self.assertLessEqual(abs(float(out_info["audio"]["duration"]) - float(out_info["video"]["duration"])), 0.25)


if __name__ == "__main__":
    unittest.main()
