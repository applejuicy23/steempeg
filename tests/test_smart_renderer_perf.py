"""Tests for Smart Renderer GPU encoder selection, repair span cap, and pause handling."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from steempeg.render.smart_renderer import repair_original_export
from steempeg.ui.render_thread import RenderThread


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
            ffprobe_bin = root / "ffprobe"
            ffmpeg_bin.write_text("", encoding="utf-8")
            ffprobe_bin.write_text("", encoding="utf-8")
            src = root / "session.mpd"
            src.write_text("<MPD/>", encoding="utf-8")
            out = root / "out.mp4"

            def fake_run(argv, *, env=None, on_frame=None, on_progress=None):
                cmd = [str(x) for x in argv]
                seen_cmds.append(cmd)
                exe = Path(cmd[0]).name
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


if __name__ == "__main__":
    unittest.main()
