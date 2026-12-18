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


if __name__ == "__main__":
    unittest.main()
