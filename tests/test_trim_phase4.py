"""Automated tests for Steempeg v62 Phase 4: Multi-Trim Export, Hybrid Mode B & Queue UI."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

from steempeg.core.trim_model import TrimSegment, TrimSnapshot
from steempeg.render.export_presets import apply_preset_to_job
from steempeg.render.multi_trim import (
    build_multi_trim_filter_complex,
    build_multi_trim_input_args,
    compute_quantized_audio_ranges,
    normalize_trim_ranges,
    probe_media_streams,
    probe_video_packets,
    slice_ranges_for_mpds,
    total_trim_duration_sec,
    validate_parts_for_stream_copy,
)
from steempeg.render.original_cut import OriginalExportError
from steempeg.render.queue import (
    JobStatus,
    RenderJob,
    RenderJobSettings,
    RenderQueue,
    job_from_dict,
    job_to_dict,
)
from steempeg.render.queue_display import (
    format_job_trim,
    format_job_trim_details,
    job_has_trim,
)
from steempeg.render.queue_history import RenderBatchRecord, snapshot_completed_job
from steempeg.render.target_size import clip_duration_and_height, retarget_job_file_size
from steempeg.ui.render_complete_dialog import RenderCompleteDialog
from steempeg.ui.render_history_detail_dialog import RenderHistoryDetailDialog
from steempeg.ui.render_job_builder import resolve_render_params
from steempeg.ui.render_queue_grid import QueueGridJobCard
from steempeg.ui.render_queue_panel import QueueJobCard
from steempeg.ui.render_thread import RenderThread

REPO_ROOT = Path(__file__).resolve().parent.parent
FFMPEG_EXE = REPO_ROOT / "bin" / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
FFPROBE_EXE = REPO_ROOT / "bin" / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
REAL_STEAM_MPD = (
    REPO_ROOT
    / "build"
    / "native-dpi-steempeg-probe"
    / "clips"
    / "clip_730_20261027_212828"
    / "video"
    / "bg_730_20261027_205143"
    / "session_fixed.mpd"
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_job(
    tmp_dir: str,
    *,
    is_trim_mode: bool = False,
    trim_ranges: list[dict] | None = None,
    trim_start_ms: int = 0,
    trim_end_ms: int = 0,
) -> RenderJob:
    clip_dir = os.path.join(tmp_dir, "clip_1761390_20260509_222144")
    os.makedirs(clip_dir, exist_ok=True)
    with open(os.path.join(clip_dir, "session.mpd"), "w", encoding="utf-8") as handle:
        handle.write(
            '<MPD mediaPresentationDuration="PT60S">'
            '<Period><AdaptationSet><Representation height="1080" frameRate="60/1"/>'
            "</AdaptationSet></Period></MPD>"
        )
    seq = [str(r["id"]) for r in (trim_ranges or []) if r.get("id")]
    settings = RenderJobSettings(
        quality_text="Original (Lossless, 1080p)",
        fps_text="60 FPS (Original)",
        bitrate_text="20.0 Mbps (Original)",
        codec_text="H.265 (HEVC)",
        encoder_codec="libx265",
        save_dir=tmp_dir,
        output_basename="out",
        is_trim_mode=is_trim_mode,
        trim_start_ms=trim_start_ms,
        trim_end_ms=trim_end_ms,
        trim_ranges=list(trim_ranges or []),
        trim_sequence=seq,
        orig_fps=60,
        orig_video_mbps=20.0,
        orig_audio_kbps=192,
    )
    return RenderJob(
        clip_path=clip_dir,
        game_name="Test Game",
        clip_date="09 May 2026",
        clip_time="22:21",
        game_icon_path="",
        settings=settings,
    )


class Phase4PureLogicTests(unittest.TestCase):
    """Pure Python tests for Multi-Trim planning, compatibility, target size & queue helpers."""

    def test_original_with_trim_disabled_ignores_saved_ranges_and_encoder_probes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            job = _make_sample_job(
                d, is_trim_mode=False, trim_start_ms=1000, trim_end_ms=11000,
                trim_ranges=[{"id": "old", "start_ms": 1000, "end_ms": 11000}],
            )
            with mock.patch("steempeg.ui.render_job_builder.capabilities.av1_encoder_available") as probe:
                params = resolve_render_params(job, "ffmpeg")
            probe.assert_not_called()
            self.assertEqual(params.trim_ranges, [])
            self.assertEqual(params.trim_duration_sec, -1.0)
            self.assertEqual(params.trim_start_sec, -1.0)

    def test_normalize_ranges_and_slicing(self) -> None:
        raw = [(5.0, 7.0), (-2.0, 1.5), (1.0, 4.0), (8.0, 8.0), (9.0, float("nan"))]
        norm = normalize_trim_ranges(raw)
        self.assertEqual(norm, [(0.0, 1.5), (1.5, 4.0), (5.0, 7.0)])
        self.assertAlmostEqual(total_trim_duration_sec(norm), 6.0, places=6)

        with tempfile.TemporaryDirectory() as d:
            m1 = os.path.join(d, "p1.mpd")
            m2 = os.path.join(d, "p2.mpd")
            Path(m1).write_text('<MPD mediaPresentationDuration="PT5S"/>', encoding="utf-8")
            Path(m2).write_text('<MPD mediaPresentationDuration="PT5S"/>', encoding="utf-8")
            sliced = slice_ranges_for_mpds([m1, m2], [(1.0, 3.0), (4.0, 7.0), (8.0, 9.0)])
            self.assertEqual(sliced[0][0], m1)
            self.assertEqual(sliced[0][1], [(1.0, 3.0), (4.0, 5.0)])
            self.assertEqual(sliced[1][0], m2)
            self.assertEqual(sliced[1][1], [(0.0, 2.0), (3.0, 4.0)])

    def test_filter_complex_builders_and_inputs(self) -> None:
        ranges = [(1.25, 3.0), (5.5, 8.25)]
        inputs = build_multi_trim_input_args(r"C:\clip\session.mpd", ranges)
        self.assertEqual(len(inputs), 2)
        self.assertIn("-ss 1.250000 -t 2.250000", inputs[0])
        self.assertIn("-ss 5.500000 -t 3.250000", inputs[1])

        graph_av, maps_av = build_multi_trim_filter_complex(
            ranges, has_audio=True, audio_only=False, video_post_filter="scale=-2:720"
        )
        self.assertIn("concat=n=2:v=1:a=1[vcat][aout]", graph_av)
        self.assertIn("[vcat]scale=-2:720[vout]", graph_av)
        self.assertEqual(maps_av, ["-map", "[vout]", "-map", "[aout]"])

        graph_vo, maps_vo = build_multi_trim_filter_complex(
            ranges,
            has_audio=False,
            audio_only=False,
            video_post_filter="scale=trunc(iw/2)*2:trunc(ih/2)*2",
        )
        self.assertIn("concat=n=2:v=1:a=0[vcat]", graph_vo)
        self.assertEqual(maps_vo, ["-map", "[vout]"])

        graph_ao, maps_ao = build_multi_trim_filter_complex(ranges, has_audio=True, audio_only=True)
        self.assertIn("concat=n=2:v=0:a=1[aout]", graph_ao)
        self.assertEqual(maps_ao, ["-map", "[aout]"])

    def test_validate_parts_compatibility_and_quantized_audio(self) -> None:
        base = {
            "codec_name": "h264",
            "codec_tag": "avc1",
            "profile": "Main",
            "level": 51,
            "pix_fmt": "yuvj420p",
            "width": 1920,
            "height": 1080,
            "sar": "1:1",
            "time_base": "1/90000",
            "color_range": "pc",
            "color_space": "bt709",
            "color_transfer": "bt709",
            "color_primaries": "bt709",
            "packets": 90,
            "dts_backwards": 0,
            "dts_equal": 0,
            "v_dur": 1.500,
            "extradata_hash": "aaa",
        }
        p2 = dict(base, extradata_hash="bbb", v_dur=3.483)
        ok, reason, tag = validate_parts_for_stream_copy([base, p2])
        self.assertTrue(ok, reason)
        self.assertEqual(tag, "avc1")

        # Profile synonym (Constrained Baseline vs Baseline) passes.
        b1 = dict(base, profile="Constrained Baseline")
        b2 = dict(base, profile="Baseline")
        self.assertTrue(validate_parts_for_stream_copy([b1, b2])[0])

        # Time_base mismatch rejected.
        bad_tb = dict(p2, time_base="1/15360")
        ok_tb, msg_tb, _ = validate_parts_for_stream_copy([base, bad_tb])
        self.assertFalse(ok_tb)
        self.assertIn("time_base", msg_tb)

        # HEVC mismatched extradata prefers hev1.
        h1 = dict(base, codec_name="hevc", codec_tag="hev1", extradata_hash="h1")
        h2 = dict(base, codec_name="hevc", codec_tag="hev1", extradata_hash="h2")
        ok_h, _, tag_h = validate_parts_for_stream_copy([h1, h2])
        self.assertTrue(ok_h)
        self.assertEqual(tag_h, "hev1")

        # Quantized audio ranges align exact video duration and clamp to clip end.
        q = compute_quantized_audio_ranges(
            [(1.0, 2.5), (9.0, 12.5)],
            [base, p2],
            source_video_offset=0.5,
            source_duration=13.0,
        )
        self.assertEqual(len(q), 2)
        self.assertAlmostEqual(q[0][0], 1.5, places=6)
        self.assertAlmostEqual(q[0][1] - q[0][0], 1.500, places=6)
        self.assertAlmostEqual(q[1][0], 9.5, places=6)
        self.assertAlmostEqual(q[1][1] - q[1][0], 3.483, places=6)

    def test_queue_display_target_size_and_presets_with_multi_trim(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            ranges = [
                {"id": "s1", "start_ms": 2000, "end_ms": 5000, "color": "#ffcc00"},
                {"id": "s2", "start_ms": 10000, "end_ms": 18000, "color": "#38bdf8"},
            ]
            job = _make_sample_job(
                d,
                is_trim_mode=True,
                trim_ranges=ranges,
                trim_start_ms=2000,
                trim_end_ms=5000,
            )
            self.assertTrue(job_has_trim(job.settings))
            self.assertEqual(format_job_trim(job.settings), "✂️ 2 trims · 0:11")
            details = format_job_trim_details(job.settings)
            self.assertIn("#1 00:02.000 — 00:05.000", details)
            self.assertIn("#2 00:10.000 — 00:18.000", details)

            # Single-trim preserves exact v61 format.
            single = _make_sample_job(d, is_trim_mode=True, trim_start_ms=2000, trim_end_ms=5000)
            self.assertEqual(format_job_trim(single.settings), "✂️ 0:02 — 0:05")

            # Legacy job without trim_ranges behaves cleanly.
            full = _make_sample_job(d, is_trim_mode=False)
            self.assertFalse(job_has_trim(full.settings))
            self.assertEqual(format_job_trim(full.settings), "Full clip")

            # Target file size sums all Multi-Trim segments (3s + 8s = 11s), not just segment #1.
            job.settings.quality_text = "Target File Size (Custom)"
            job.settings.custom_target_mb = 25
            dur_s, _ = clip_duration_and_height(job)
            self.assertAlmostEqual(dur_s, 11.0, places=3)
            plan = retarget_job_file_size(job)
            self.assertIsNotNone(plan)

            # Applying an export preset keeps trim_ranges & trim_sequence intact.
            preset = RenderJobSettings(quality_text="720p", codec_text="H.264 (AVC)")
            apply_preset_to_job(job, preset, preset_name="Share720")
            self.assertEqual(len(job.settings.trim_ranges), 2)
            self.assertEqual(job.settings.trim_sequence, ["s1", "s2"])

            # Mutating original dict after queue resolve doesn't mutate resolved params.
            params = resolve_render_params(job, str(FFMPEG_EXE))
            self.assertIsNotNone(params)
            self.assertEqual(params.trim_ranges, [(2.0, 5.0), (10.0, 18.0)])
            job.settings.trim_ranges[0]["end_ms"] = 4000
            self.assertEqual(params.trim_ranges, [(2.0, 5.0), (10.0, 18.0)])

            # JSON round-trip preserves Multi-Trim and smart_renderer fields.
            job.settings.smart_renderer = False
            q = RenderQueue()
            q.add(job)
            restored_q = RenderQueue.from_json_list(q.to_json_list())
            self.assertEqual(len(restored_q), 1)
            rjob = restored_q.jobs[0]
            self.assertEqual(len(rjob.settings.trim_ranges), 2)
            self.assertEqual(rjob.settings.trim_sequence, ["s1", "s2"])
            self.assertFalse(rjob.settings.smart_renderer)
            rparams = resolve_render_params(rjob, str(FFMPEG_EXE))
            self.assertIsNotNone(rparams)
            self.assertFalse(rparams.smart_renderer)

            # History record preserves Multi-Trim.
            batch = snapshot_completed_job(rjob, rjob.output_file)
            loaded_batch = RenderBatchRecord.from_dict(batch.to_dict())
            self.assertIsNotNone(loaded_batch)
            re_job = job_from_dict(loaded_batch.jobs[0])
            self.assertIsNotNone(re_job)
            self.assertEqual(len(re_job.settings.trim_ranges), 2)


class Phase4QtQueueUiTests(unittest.TestCase):
    """Offscreen Qt UI tests for Multi-Trim cards, tooltips, and History Detail dialog."""

    def test_queue_cards_and_history_detail_show_multi_trim(self) -> None:
        _ensure_qapp()
        with tempfile.TemporaryDirectory() as d:
            ranges = [
                {"id": "a", "start_ms": 1000, "end_ms": 4000, "color": "#ffcc00"},
                {"id": "b", "start_ms": 8000, "end_ms": 14000, "color": "#38bdf8"},
            ]
            job = _make_sample_job(
                d,
                is_trim_mode=True,
                trim_ranges=ranges,
                trim_start_ms=1000,
                trim_end_ms=4000,
            )

            card = QueueJobCard(job)
            self.assertEqual(card._trim_label.text(), "✂️ 2 trims · 0:09")
            self.assertFalse(card._trim_label.isHidden())
            self.assertIn("#1 00:01.000", card._trim_label.toolTip())

            gcard = QueueGridJobCard(job)
            self.assertEqual(gcard._trim_label.text(), "✂️ 2 trims · 0:09")
            self.assertFalse(gcard._trim_label.isHidden())
            self.assertIn("#1 00:01.000", gcard._trim_label.toolTip())
            gcard.close()
            card.close()

            entry = job_to_dict(job)
            entry["status"] = JobStatus.COMPLETED.value
            dlg = RenderHistoryDetailDialog(entry)
            labels = [w.text() for w in dlg.findChildren(QLabel)]
            joined = "\n".join(labels)
            self.assertIn("2 trims · 0:09", joined)
            self.assertIn("#1 00:01.000 — 00:04.000", joined)
            self.assertIn("#2 00:08.000 — 00:14.000", joined)
            dlg.close()

            complete_dlg = RenderCompleteDialog(
                job, os.path.join(d, "out.mp4"), elapsed_seconds=1.2
            )
            comp_labels = "\n".join(w.text() for w in complete_dlg.findChildren(QLabel))
            self.assertIn("2 trims · 0:09", comp_labels)
            complete_dlg.close()


def _have_ffmpeg() -> bool:
    return FFMPEG_EXE.is_file() and FFPROBE_EXE.is_file()


@unittest.skipUnless(_have_ffmpeg(), "FFmpeg and ffprobe required")
class Phase4RealMediaIntegrationTests(unittest.TestCase):
    """Real FFmpeg/ffprobe export verification across Original, Smart Renderer & presets."""

    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()
        cls._tmp = tempfile.TemporaryDirectory(prefix="steempeg-phase4-fixtures-")
        root = Path(cls._tmp.name)
        cls.ff = str(FFMPEG_EXE)
        cls.fp = str(FFPROBE_EXE)

        # Synthetic 14s 30fps H.264 clip with B-frames, long GOP & color bands:
        # 0..4s red, 4..8s blue, 8..14s green (to verify touching seams & GOP handling).
        cls.h264_seam = root / "synth_h264_seam.mp4"
        subprocess.run(
            [
                cls.ff, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "color=red:s=320x240:r=30:d=4",
                "-f", "lavfi", "-i", "color=blue:s=320x240:r=30:d=4",
                "-f", "lavfi", "-i", "color=green:s=320x240:r=30:d=6",
                "-f", "lavfi", "-i", "sine=f=440:r=48000:d=14",
                "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                "-map", "[v]", "-map", "3:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "120", "-bf", "3",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                str(cls.h264_seam),
            ],
            check=True,
        )

        # Synthetic 16s 24fps HEVC clip with B-frames & regular 1s IDR keyframes.
        cls.hevc_24 = root / "synth_hevc_24.mp4"
        subprocess.run(
            [
                cls.ff, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=320x240:r=24:d=16",
                "-f", "lavfi", "-i", "sine=f=520:r=48000:d=16",
                "-c:v", "libx265", "-preset", "ultrafast",
                "-x265-params", "keyint=24:min-keyint=24:scenecut=0:bframes=2:log-level=error",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                str(cls.hevc_24),
            ],
            check=True,
        )

        # Synthetic 16s 30fps H.264 clip with 1s closed GOPs & B-frames for copy/repair tests.
        cls.h264_gop = root / "synth_h264_gop.mp4"
        subprocess.run(
            [
                cls.ff, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=16",
                "-f", "lavfi", "-i", "sine=f=440:r=48000:d=16",
                "-c:v", "libx264", "-preset", "ultrafast",
                "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-bf", "2",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                str(cls.h264_gop),
            ],
            check=True,
        )

        # Unsupported VP9 video in MP4 for Scenario F unrecoverable Original test.
        cls.vp9_clip = root / "synth_vp9.mp4"
        subprocess.run(
            [
                cls.ff, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=160x120:r=24:d=4",
                "-c:v", "libvpx-vp9", "-b:v", "200k",
                str(cls.vp9_clip),
            ],
            check=True,
        )

        # Video-only H.264 clip (no audio stream).
        cls.no_audio = root / "synth_no_audio.mp4"
        subprocess.run(
            [
                cls.ff, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=6",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(cls.no_audio),
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _run_render_thread_full(
        self, *, progress_out: list[str] | None = None, **kwargs
    ) -> tuple[bool, str, str, dict | None]:
        rt = RenderThread(**kwargs)
        results: list[tuple[bool, str, str]] = []
        progress_msgs = progress_out if progress_out is not None else []
        rt.progress_signal.connect(progress_msgs.append, Qt.ConnectionType.DirectConnection)
        rt.finished_signal.connect(
            lambda ok, err, out: results.append((ok, err, out)),
            Qt.ConnectionType.DirectConnection,
        )
        rt.run()
        self.assertEqual(len(results), 1)
        if rt.last_original_stats is not None:
            self.assertTrue(progress_msgs)
            for msg in progress_msgs:
                self.assertRegex(msg, r"^Rendering \(\d+(?:\.\d+)?%\)$")
        return (*results[0], rt.last_original_stats)

    def _run_render_thread(self, **kwargs) -> tuple[bool, str, str]:
        ok, err, out, _ = self._run_render_thread_full(**kwargs)
        return ok, err, out

    def _frame_md5s(self, media_path: Path) -> list[str]:
        raw = subprocess.check_output(
            [
                self.ff, "-nostdin", "-v", "error",
                "-i", str(media_path),
                "-map", "0:v:0",
                "-f", "framemd5", "-",
            ],
            text=True,
        )
        return [
            line.split(",")[-1].strip()
            for line in raw.splitlines()
            if line and not line.startswith("#")
        ]

    def _corrupt_nonkey_packets(
        self, src_mp4: Path, dst_mp4: Path, target_times_sec: Sequence[float]
    ) -> None:
        raw = subprocess.check_output(
            [
                self.fp, "-v", "error", "-select_streams", "v:0",
                "-show_packets", "-show_entries", "packet=pts_time,pos,size,flags",
                "-of", "json", str(src_mp4),
            ],
            text=True,
        )
        pkts = json.loads(raw or "{}").get("packets") or []
        data = bytearray(src_mp4.read_bytes())
        corrupted = 0
        for target_t in target_times_sec:
            cand = None
            best_diff = 999.0
            for p in pkts:
                if "K" in (p.get("flags") or ""):
                    continue
                pos = int(p.get("pos") or -1)
                size = int(p.get("size") or 0)
                pt = float(p.get("pts_time") or -1.0)
                diff = abs(pt - target_t)
                if pos > 0 and size > 48 and diff < 0.4 and diff < best_diff:
                    best_diff = diff
                    cand = (pos, size)
            self.assertIsNotNone(cand, f"No non-keyframe packet near {target_t}s")
            pos, size = cand
            span = min(48, size - 16)
            for off in range(pos + 16, pos + 16 + span):
                data[off] ^= 0xFF
            corrupted += 1
        self.assertEqual(corrupted, len(target_times_sec))
        dst_mp4.write_bytes(data)
        dec = subprocess.run(
            [
                self.ff, "-nostdin", "-v", "error",
                "-err_detect", "+crccheck+bitstream+buffer+explode",
                "-i", str(dst_mp4), "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
        )
        self.assertTrue(
            dec.returncode != 0 or bool(dec.stderr.strip()),
            "Corrupted fixture unexpectedly decoded with zero errors",
        )

    def _assert_clean_video(
        self, out_path: Path, expected_pkts: int, *, expect_audio: bool = True
    ) -> None:
        vp = probe_video_packets(self.fp, str(out_path))
        self.assertEqual(vp["packets"], expected_pkts)
        self.assertEqual(vp["dts_backwards"], 0)
        self.assertEqual(vp["dts_equal"], 0)
        st = probe_media_streams(self.fp, str(out_path))
        self.assertEqual(st["has_audio"], expect_audio)
        if expect_audio:
            a_dur = float((st["audio"] or {}).get("duration") or 0.0)
            self.assertLess(abs(a_dur - vp["v_dur"]), 0.08)
        dec = subprocess.run(
            [
                self.ff, "-nostdin", "-xerror", "-v", "error",
                "-i", str(out_path),
                "-fps_mode", "passthrough", "-enc_time_base:v", "demux",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(dec.returncode, 0, dec.stderr)
        self.assertEqual(dec.stderr.strip(), "")

    def test_phase4a_touching_seam_subsecond_boundaries_and_video_only(self) -> None:
        # Touching seam at red/blue [3.5..4.0] + [4.0..4.5] + start/end = 2.0s @30fps = 60 frames.
        ranges = [(0.0, 0.4), (3.5, 4.0), (4.0, 4.5), (13.3, 13.9)]
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out_seam.mp4"
            ok, err, _ = self._run_render_thread(
                mpd_paths=[str(self.h264_seam)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_ranges=ranges,
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok, err)
            self._assert_clean_video(out, 60, expect_audio=True)

            # Frame boundaries: [0..11]=red, [12..26]=red, [27..41]=blue, [42..59]=green.
            raw = subprocess.check_output(
                [
                    self.ff, "-nostdin", "-v", "error", "-i", str(out),
                    "-vf", "scale=1x1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
                ]
            )
            pixels = [tuple(raw[i : i + 3]) for i in range(0, len(raw), 3)]
            self.assertEqual(len(pixels), 60)
            self.assertGreater(pixels[26][0], 200)
            self.assertGreater(pixels[27][2], 200)
            self.assertGreater(pixels[42][1], 100)

            # Regression check: single-trim keeps legacy TM export working in Original without
            # re-encoding full healthy stream when copied or short.
            out_single = Path(d) / "out_single.mp4"
            ok_s, err_s, _ = self._run_render_thread(
                mpd_paths=[str(self.h264_seam)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_single),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_start_sec=3.5,
                trim_duration_sec=1.0,
                trim_ranges=[(3.5, 4.5)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_s, err_s)
            self._assert_clean_video(out_single, 30, expect_audio=True)

            # Scenario F: forced error in Original must NOT fall back to full re-encode.
            out_forced_fail = Path(d) / "forced_fail.mp4"
            with mock.patch(
                "steempeg.render.smart_renderer.export_original_trimmed",
                side_effect=OriginalExportError("simulated stream-copy failure"),
            ):
                ok_ffb, err_ffb, _ = self._run_render_thread(
                    mpd_paths=[str(self.hevc_24)],
                    quality_text="Original (Lossless, 240p)",
                    output_file=str(out_forced_fail),
                    ffmpeg_exe=self.ff,
                    save_dir=d,
                    selected_encoder="libx264",
                    video_bitrate="2000k",
                    fps_text="24 FPS (Original)",
                    audio_only=False,
                    mute_audio=False,
                    audio_format="AAC",
                    audio_bitrate_kbps="128k",
                    trim_ranges=[(0.5, 1.5), (4.0, 5.0)],
                    smart_renderer=True,
                    encode_speed="ultrafast",
                )
            self.assertFalse(ok_ffb)
            self.assertIn("simulated stream-copy failure", err_ffb)
            self.assertFalse(out_forced_fail.exists())

            # Video-only clip export (no audio stream in source).
            out_na = Path(d) / "out_no_audio.mp4"
            ok_na, err_na, _ = self._run_render_thread(
                mpd_paths=[str(self.no_audio)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_na),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_ranges=[(0.5, 1.5), (3.0, 4.2)],  # 2.2s = 66 frames
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_na, err_na)
            self._assert_clean_video(out_na, 66, expect_audio=False)
            self.assertEqual(
                [f.name for f in Path(d).iterdir() if f.name.startswith("temp_")], []
            )

    def test_original_keeps_held_opening_frame_and_late_audio(self) -> None:
        """A Steam recording can display one frame for seconds before audio begins."""
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "held.mp4"
            subprocess.run(
                [
                    self.ff, "-nostdin", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=10",
                    "-itsoffset", "2.2", "-f", "lavfi", "-i", "sine=f=500:r=48000:d=7.8",
                    "-vf", r"select=eq(n\,0)+gte(n\,60)", "-fps_mode", "passthrough",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
                    "-bf", "0", "-c:a", "aac", str(src),
                ],
                check=True,
            )
            for ranges, expected in [([(0.4, 1.4)], 1.0), ([(0.4, 5.4), (6.0, 9.0)], 8.0)]:
                out = Path(d) / f"held_{len(ranges)}.mp4"
                ok, err, _, stats = self._run_render_thread_full(
                    mpd_paths=[str(src)], quality_text="Original", fps_text="Original",
                    output_file=str(out), ffmpeg_exe=self.ff, save_dir=d,
                    selected_encoder="libx264", video_bitrate="2M", audio_only=False,
                    mute_audio=False, audio_format="AAC", audio_bitrate_kbps="128k",
                    trim_ranges=ranges, smart_renderer=True,
                )
                self.assertTrue(ok, err)
                self.assertAlmostEqual(stats["v_dur"], expected, delta=0.05)
                self._assert_clean_video(out, stats["packets"])
                pcm = subprocess.check_output([
                    self.ff, "-v", "error", "-i", str(out), "-vn", "-ar", "8000",
                    "-ac", "1", "-f", "u8", "-",
                ])
                # The first trim starts 1.8 s before the sine wave. A later
                # trim must not incur that initial silence for a second time.
                self.assertLess(max(abs(v - 128) for v in pcm[:int(1.7 * 8000)]), 3)
                if len(ranges) > 1:
                    self.assertGreater(max(pcm[2 * 8000:3 * 8000]), 132)
                    self.assertGreater(max(pcm[5 * 8000:6 * 8000]), 132)

    def test_matrix_scenarios_a_b_healthy_original_and_single_trim(self) -> None:
        """Scenarios A & B (H.264/HEVC) + 1 Trim + short/mixed ranges without env var."""
        # No STEEMPEG_SMART_RENDERER env var should be required for Original exports.
        h264_src_hashes = set(self._frame_md5s(self.h264_gop))
        hevc_src_hashes = set(self._frame_md5s(self.hevc_24))

        with tempfile.TemporaryDirectory() as d, mock.patch.dict(
            os.environ, {}, clear=False
        ):
            os.environ.pop("STEEMPEG_SMART_RENDERER", None)
            os.environ.pop("STEEMPEG_SMART_TRIM", None)

            # Scenario A: Original + 3 healthy Trims + Smart Renderer OFF (H.264).
            out_a_h264 = Path(d) / "a_h264.mp4"
            ok, err, _, stats = self._run_render_thread_full(
                mpd_paths=[str(self.h264_gop)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_a_h264),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_ranges=[(0.25, 3.6), (5.2, 8.7), (10.3, 14.4)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok, err)
            self.assertIsNotNone(stats)
            self.assertGreater(stats["copied_frames"], 150)
            self.assertEqual(stats["repaired_frames"], 0)
            self.assertEqual(stats["damaged_gops"], 0)
            self._assert_clean_video(out_a_h264, stats["packets"], expect_audio=True)
            out_hashes = self._frame_md5s(out_a_h264)
            matched = sum(1 for h in out_hashes if h in h264_src_hashes)
            self.assertGreaterEqual(matched, stats["copied_frames"])

            # Scenario B: Original + 3 healthy Trims + Smart Renderer ON (HEVC + mixed short).
            out_b_hevc = Path(d) / "b_hevc.mp4"
            ok_b, err_b, _, stats_b = self._run_render_thread_full(
                mpd_paths=[str(self.hevc_24)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_b_hevc),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="hevc_nvenc",
                video_bitrate="2000k",
                fps_text="24 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_ranges=[(0.25, 0.8), (2.2, 8.8), (11.2, 15.1)],
                smart_renderer=True,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_b, err_b)
            self.assertIsNotNone(stats_b)
            self.assertGreater(stats_b["copied_frames"], 120)
            self.assertEqual(stats_b["repaired_frames"], 0)
            self.assertEqual(stats_b["damaged_gops"], 0)
            vp_b = probe_video_packets(self.fp, str(out_b_hevc))
            self.assertEqual(vp_b["time_base"], "1/90000")
            self.assertEqual(vp_b["codec_tag"], "hev1")
            self._assert_clean_video(out_b_hevc, stats_b["packets"], expect_audio=True)
            out_hevc_hashes = self._frame_md5s(out_b_hevc)
            self.assertGreaterEqual(
                sum(1 for h in out_hevc_hashes if h in hevc_src_hashes),
                stats_b["copied_frames"],
            )

            # Single Trim (1 Trim) in Original with Smart Renderer OFF also stream-copies body.
            out_1t = Path(d) / "single_orig.mp4"
            ok_1t, err_1t, _, stats_1t = self._run_render_thread_full(
                mpd_paths=[str(self.h264_gop)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_1t),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_start_sec=1.3,
                trim_duration_sec=5.4,
                trim_ranges=[(1.3, 6.7)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_1t, err_1t)
            self.assertGreater(stats_1t["copied_frames"], 90)
            self.assertEqual(stats_1t["repaired_frames"], 0)
            self._assert_clean_video(out_1t, stats_1t["packets"], expect_audio=True)

            # 0-Trim Original copy (no Trim active) preserves full video with stream copy.
            out_0t = Path(d) / "full_orig.mp4"
            ok_0t, err_0t, _ = self._run_render_thread(
                mpd_paths=[str(self.h264_gop)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_0t),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_0t, err_0t)
            self._assert_clean_video(out_0t, 480, expect_audio=True)

    def test_matrix_scenarios_c_d_damage_repair_and_scenario_f_no_reencode(self) -> None:
        """Scenarios C, D (1 & 2+ damaged Trims + healthy copy) and Scenario F."""
        src_hashes = set(self._frame_md5s(self.h264_gop))
        ranges = [(0.2, 3.8), (5.2, 9.8), (11.2, 15.6)]

        with tempfile.TemporaryDirectory() as d:
            # Scenario C: damage inside Trim 2 (GOP ~7.5s) only.
            dmg_c = Path(d) / "dmg_c.mp4"
            self._corrupt_nonkey_packets(self.h264_gop, dmg_c, [7.5])

            # Smart Renderer OFF does not scan/repair interior GOPs; if corruption lies at a seam
            # verify_multi_trim_output fails without silent re-encode, otherwise no GOPs repaired.
            out_c_off = Path(d) / "c_off.mp4"
            ok_off, err_off, _, st_off = self._run_render_thread_full(
                mpd_paths=[str(dmg_c)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_c_off),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_ranges=ranges,
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            if ok_off:
                self.assertIsNotNone(st_off)
                self.assertEqual(st_off["repaired_frames"], 0)
                self.assertEqual(st_off["damaged_gops"], 0)
            else:
                self.assertIn("Original", err_off)
                self.assertFalse(out_c_off.exists())

            # Smart Renderer ON on Scenario C -> repairs damaged GOP locally, copies healthy GOPs.
            out_c_on = Path(d) / "c_on.mp4"
            ok_c, err_c, _, stats_c = self._run_render_thread_full(
                mpd_paths=[str(dmg_c)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_c_on),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_ranges=ranges,
                smart_renderer=True,
                deep_verify=True,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_c, err_c)
            self.assertGreaterEqual(stats_c["damaged_gops"], 1)
            self.assertGreater(stats_c["repaired_frames"], 0)
            self.assertGreater(stats_c["copied_frames"], 150)
            self.assertEqual(stats_c["modes"], ["stream_copy", "repaired_partial", "stream_copy"])
            self._assert_clean_video(out_c_on, stats_c["packets"], expect_audio=True)
            out_c_hashes = self._frame_md5s(out_c_on)
            self.assertGreaterEqual(
                sum(1 for h in out_c_hashes if h in src_hashes),
                stats_c["copied_frames"],
            )

            # Scenario D: damage inside Trim 1 (~2.5s) AND Trim 3 (~13.5s).
            dmg_d = Path(d) / "dmg_d.mp4"
            self._corrupt_nonkey_packets(self.h264_gop, dmg_d, [2.5, 13.5])
            out_d_on = Path(d) / "d_on.mp4"
            ok_d, err_d, _, stats_d = self._run_render_thread_full(
                mpd_paths=[str(dmg_d)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_d_on),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_ranges=ranges,
                smart_renderer=True,
                deep_verify=True,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_d, err_d)
            self.assertGreaterEqual(stats_d["damaged_gops"], 2)
            self.assertGreater(stats_d["repaired_frames"], 0)
            self.assertGreater(stats_d["copied_frames"], 120)
            self.assertEqual(
                stats_d["modes"], ["repaired_partial", "stream_copy", "repaired_partial"]
            )
            self._assert_clean_video(out_d_on, stats_d["packets"], expect_audio=True)
            out_d_hashes = self._frame_md5s(out_d_on)
            self.assertGreaterEqual(
                sum(1 for h in out_d_hashes if h in src_hashes),
                stats_d["copied_frames"],
            )

            # Scenario F: unsupported codec (VP9) and non-MP4 container fail cleanly (no re-encode).
            out_f_vp9 = Path(d) / "f_vp9.mp4"
            ok_f1, err_f1, _ = self._run_render_thread(
                mpd_paths=[str(self.vp9_clip)],
                quality_text="Original (Lossless, 120p)",
                output_file=str(out_f_vp9),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="500k",
                fps_text="24 FPS (Original)",
                audio_only=False,
                mute_audio=True,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_ranges=[(0.5, 1.5), (2.0, 3.0)],
                smart_renderer=True,
                encode_speed="ultrafast",
            )
            self.assertFalse(ok_f1)
            self.assertIn("Original", err_f1)
            self.assertFalse(out_f_vp9.exists())

            out_f_webm = Path(d) / "f_bad_ext.webm"
            ok_f2, err_f2, _ = self._run_render_thread(
                mpd_paths=[str(self.h264_gop)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out_f_webm),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_start_sec=1.0,
                trim_duration_sec=2.0,
                trim_ranges=[(1.0, 3.0)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertFalse(ok_f2)
            self.assertIn("MP4", err_f2)
            self.assertFalse(out_f_webm.exists())

    def test_matrix_scenario_e_non_original_presets_reencode(self) -> None:
        """Scenario E: 720p/1080p presets re-encode all Multi-Trim segments whether SR ON/OFF."""
        with tempfile.TemporaryDirectory() as d:
            for smart in (False, True):
                out = Path(d) / f"preset_120p_{int(smart)}.mp4"
                ok, err, _, stats = self._run_render_thread_full(
                    mpd_paths=[str(self.h264_gop)],
                    quality_text="120p",
                    output_file=str(out),
                    ffmpeg_exe=self.ff,
                    save_dir=d,
                    selected_encoder="libx264",
                    video_bitrate="1200k",
                    fps_text="30 FPS (Original)",
                    audio_only=False,
                    mute_audio=False,
                    audio_format="AAC",
                    audio_bitrate_kbps="128k",
                    trim_ranges=[(0.5, 2.0), (5.0, 6.5), (10.0, 11.5)],
                    smart_renderer=smart,
                    encode_speed="ultrafast",
                )
                self.assertTrue(ok, err)
                self.assertIsNone(stats)
                self._assert_clean_video(out, 135, expect_audio=True)
                st = probe_media_streams(self.fp, str(out))
                self.assertEqual(int(st["video"]["height"]), 120)

    @unittest.skipUnless(REAL_STEAM_MPD.is_file(), "Real Steam MPD fixture not present")
    def test_real_steam_mpd_original_single_multi_and_damaged_chunk(self) -> None:
        """Real Steam HEVC+AAC .mpd: 1 Trim (SR OFF), 2+ Trim (SR OFF/ON), and corrupt chunk."""
        src_folder = REAL_STEAM_MPD.parent
        with tempfile.TemporaryDirectory() as d:
            # 1 Trim Original + Smart Renderer OFF.
            out_1 = Path(d) / "mpd_1trim_off.mp4"
            ok_1, err_1, _, st_1 = self._run_render_thread_full(
                mpd_paths=[str(REAL_STEAM_MPD)],
                quality_text="Original (Lossless, 1440p)",
                output_file=str(out_1),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="hevc_nvenc",
                video_bitrate="16500k",
                fps_text="60 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_start_sec=0.5,
                trim_duration_sec=6.3,
                trim_ranges=[(0.5, 6.8)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_1, err_1)
            self.assertGreater(st_1["copied_frames"], 120)
            self._assert_clean_video(out_1, st_1["packets"], expect_audio=True)

            # 2+ Trim Original + Smart Renderer OFF & ON (including short + multi-KF).
            ranges = [(0.3, 0.9), (2.2, 7.6), (8.4, 13.8)]
            for sr in (False, True):
                out_m = Path(d) / f"mpd_multi_{int(sr)}.mp4"
                ok_m, err_m, _, st_m = self._run_render_thread_full(
                    mpd_paths=[str(REAL_STEAM_MPD)],
                    quality_text="Original (Lossless, 1440p)",
                    output_file=str(out_m),
                    ffmpeg_exe=self.ff,
                    save_dir=d,
                    selected_encoder="hevc_nvenc",
                    video_bitrate="16500k",
                    fps_text="60 FPS (Original)",
                    audio_only=False,
                    mute_audio=False,
                    audio_format="Copy",
                    audio_bitrate_kbps="192k",
                    trim_ranges=ranges,
                    smart_renderer=sr,
                    encode_speed="ultrafast",
                )
                self.assertTrue(ok_m, err_m)
                self.assertGreater(st_m["copied_frames"], 200)
                self.assertEqual(st_m["repaired_frames"], 0)
                self._assert_clean_video(out_m, st_m["packets"], expect_audio=True)

            # Copy Steam MPD folder and corrupt packet #20 slice header in chunk-stream0-00003.m4s.
            dmg_dir = Path(d) / "steam_dmg"
            shutil.copytree(src_folder, dmg_dir)
            chunk3 = dmg_dir / "chunk-stream0-00003.m4s"
            init_b = (dmg_dir / "init-stream0.m4s").read_bytes()
            raw = bytearray(chunk3.read_bytes())
            probe_blob = Path(d) / "chunk3_probe.mp4"
            probe_blob.write_bytes(init_b + raw)
            c_pkts = json.loads(
                subprocess.check_output(
                    [
                        self.fp, "-v", "error", "-select_streams", "v:0",
                        "-show_packets", "-show_entries", "packet=pos,size",
                        "-of", "json", str(probe_blob),
                    ],
                    text=True,
                )
            )["packets"]
            pkt20_off = int(c_pkts[20]["pos"]) - len(init_b) + 4
            for off in range(pkt20_off, pkt20_off + 32):
                raw[off] = 0xFF
            chunk3.write_bytes(raw)
            dmg_mpd = dmg_dir / "session_fixed.mpd"
            probe_blob.write_bytes(init_b + bytes(raw))
            dec = subprocess.run(
                [
                    self.ff, "-nostdin", "-xerror", "-v", "error",
                    "-err_detect", "+crccheck+bitstream+buffer+explode",
                    "-i", str(probe_blob), "-map", "0:v:0", "-f", "null", "-",
                ],
                capture_output=True,
                text=True,
            )
            self.assertTrue(dec.returncode != 0 or bool(dec.stderr.strip()))

            out_dmg = Path(d) / "mpd_multi_repaired.mp4"
            dmg_ranges = [(0.0, 5.2), (5.5, 13.5)]
            ok_d, err_d, _, st_d = self._run_render_thread_full(
                mpd_paths=[str(dmg_mpd)],
                quality_text="Original (Lossless, 1440p)",
                output_file=str(out_dmg),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="hevc_nvenc",
                video_bitrate="16500k",
                fps_text="60 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate_kbps="192k",
                trim_ranges=dmg_ranges,
                smart_renderer=True,
                deep_verify=True,
                encode_speed="ultrafast",
            )
            self.assertTrue(ok_d, err_d)
            self.assertEqual(st_d["modes"], ["stream_copy", "repaired_partial"])
            self.assertGreaterEqual(st_d["damaged_gops"], 1)
            self.assertGreater(st_d["repaired_frames"], 0)
            self.assertGreater(st_d["copied_frames"], 200)
            self._assert_clean_video(out_dmg, st_d["packets"], expect_audio=True)

    @unittest.skipUnless(REAL_STEAM_MPD.is_file(), "Real Steam MPD fixture not present")
    def test_real_steam_mpd_windowed_staging_and_smooth_progress(self) -> None:
        """Windowed DASH staging (win_lo == 0 and win_lo > 0) emits smooth progress."""
        with tempfile.TemporaryDirectory() as d:
            cases = [
                ("win_start", [(0.5, 2.5)], 2.0),
                ("win_mid", [(11.0, 13.0)], 2.0),
                ("multi", [(0.3, 0.9), (2.2, 7.6), (8.4, 13.8)], 11.4),
            ]
            for name, ranges, exp_dur in cases:
                out_p = Path(d) / f"{name}.mp4"
                msgs: list[str] = []
                ok, err, _, stats = self._run_render_thread_full(
                    progress_out=msgs,
                    mpd_paths=[str(REAL_STEAM_MPD)],
                    quality_text="Original (Lossless, 1440p)",
                    output_file=str(out_p),
                    ffmpeg_exe=self.ff,
                    save_dir=d,
                    selected_encoder="hevc_nvenc",
                    video_bitrate="16500k",
                    fps_text="60 FPS (Original)",
                    audio_only=False,
                    mute_audio=False,
                    audio_format="Copy",
                    audio_bitrate_kbps="192k",
                    trim_ranges=ranges,
                    smart_renderer=False,
                    encode_speed="ultrafast",
                )
                self.assertTrue(ok, f"{name}: {err}")
                self.assertIsNotNone(stats)
                self.assertLess(abs(stats["av_diff_ms"]), 30.0)
                self.assertLess(abs(stats["v_dur"] - exp_dur), 0.25)
                self._assert_clean_video(out_p, stats["packets"], expect_audio=True)

                pcts = [float(m.split("(")[1].rstrip("%)")) for m in msgs]
                self.assertGreaterEqual(len(pcts), 8, f"{name}: {pcts}")
                self.assertTrue(all(a <= b for a, b in zip(pcts, pcts[1:])), f"{name}: {pcts}")
                mid_ticks = [p for p in pcts if 22.0 < p < 82.0]
                self.assertGreaterEqual(len(set(mid_ticks)), 2, f"{name}: {pcts}")

    @unittest.skipUnless(REAL_STEAM_MPD.is_file(), "Real Steam MPD fixture not present")
    def test_repair_original_export_handles_jump_larger_than_clip(self) -> None:
        """A DASH timestamp jump > normalized clip duration must not fail export."""
        from steempeg.render.smart_renderer import repair_original_export

        with tempfile.TemporaryDirectory() as d:
            out_p = Path(d) / "repaired_large_jump.mp4"
            msgs: list[str] = []

            def _run(argv, *, env=None, on_frame=None, on_progress=None):
                res = subprocess.run(argv, capture_output=True, text=True, env=env)
                if res.returncode != 0:
                    raise RuntimeError(res.stderr or f"exit {res.returncode}")
                return (res.stdout or "") + (res.stderr or "")

            repair_original_export(
                str(REAL_STEAM_MPD),
                str(out_p),
                self.ff,
                51.176,
                mute_audio=False,
                run=_run,
                progress=msgs.append,
                check_cancelled=lambda: None,
            )
            self.assertTrue(out_p.is_file() and out_p.stat().st_size > 0)
            vp = probe_video_packets(self.fp, str(out_p))
            self.assertEqual(int(vp["dts_backwards"]), 0)
            self.assertEqual(int(vp["dts_equal"]), 0)
            self._assert_clean_video(out_p, int(vp["packets"]), expect_audio=True)
            self.assertTrue(any(m.startswith("Fixing 0:00–") for m in msgs))
            for m in msgs:
                self.assertRegex(
                    m, r"^(?:Fixing 0:00–\d+:\d{2}|Rendering) \(\d+(?:\.\d+)?%\)$"
                )

    def test_phase4_cancellation_cleans_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "cancelled.mp4"
            rt = RenderThread(
                mpd_paths=[str(self.h264_seam)],
                quality_text="Original (Lossless, 240p)",
                output_file=str(out),
                ffmpeg_exe=self.ff,
                save_dir=d,
                selected_encoder="libx264",
                video_bitrate="2000k",
                fps_text="30 FPS (Original)",
                audio_only=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate_kbps="128k",
                trim_ranges=[(0.5, 2.5), (5.0, 8.0)],
                smart_renderer=False,
                encode_speed="ultrafast",
            )
            results: list[tuple[bool, str, str]] = []
            rt.finished_signal.connect(lambda ok, err, p: results.append((ok, err, p)))
            rt.cancel()
            rt.run()
            self.assertFalse(results[0][0])
            self.assertIn("cancelled", results[0][1].lower())
            self.assertEqual(
                [f.name for f in Path(d).iterdir() if f.name.startswith("temp_")], []
            )

    def test_healthy_original_single_trim_skips_deep_decode_faststart_and_part_mux(self) -> None:
        from steempeg.render.smart_renderer import export_original_trimmed

        seen_cmds: list[list[str]] = []

        def spy_run(argv, *, env=None, on_frame=None, on_progress=None):
            cmd = [str(x) for x in argv]
            seen_cmds.append(cmd)
            res = subprocess.run(cmd, capture_output=True, text=True, env=env)
            if res.returncode != 0:
                raise RuntimeError(res.stderr or f"exit {res.returncode}")
            return (res.stdout or "") + (res.stderr or "")

        with tempfile.TemporaryDirectory() as d:
            out_p = Path(d) / "fast_single_trim.mp4"
            stats = export_original_trimmed(
                [str(self.h264_gop)],
                str(out_p),
                self.ff,
                [(1.2, 14.8)],
                repair_damage=True,
                deep_verify=False,
                mute_audio=False,
                audio_format="Copy",
                audio_bitrate="192k",
                preferred_encoder="libx264",
                run=spy_run,
                progress=lambda _msg: None,
                check_cancelled=lambda: None,
            )
            self.assertGreater(stats["copied_frames"], 200)
            self.assertEqual(stats["repaired_frames"], 0)
            self.assertLess(abs(stats["av_diff_ms"]), 30.0)
            self._assert_clean_video(out_p, stats["packets"], expect_audio=True)

        self.assertFalse(any("-skip_loop_filter" in c for c in seen_cmds))
        self.assertFalse(any("+faststart" in c for c in seen_cmds))
        self.assertFalse(any(Path(c[-1]).name == "part_000.mp4" for c in seen_cmds))
        join_cmds = [
            c for c in seen_cmds
            if Path(c[0]).stem == "ffmpeg" and Path(c[-1]).name == "joined.mp4"
        ]
        self.assertEqual(len(join_cmds), 1)
        self.assertIn("-c:a", join_cmds[0])
        self.assertEqual(join_cmds[0][join_cmds[0].index("-c:a") + 1], "copy")
        self.assertNotIn("-/filter_complex", join_cmds[0])
        self.assertNotIn("-filter_complex_script", join_cmds[0])

        seen_cmds.clear()
        with tempfile.TemporaryDirectory() as d:
            out_aac = Path(d) / "fast_single_trim_ui_aac.mp4"
            stats_aac = export_original_trimmed(
                [str(self.h264_gop)],
                str(out_aac),
                self.ff,
                [(1.2, 14.8)],
                repair_damage=True,
                deep_verify=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate="192k",
                preferred_encoder="libx264",
                run=spy_run,
                progress=lambda _msg: None,
                check_cancelled=lambda: None,
            )
            self.assertLess(abs(stats_aac["av_diff_ms"]), 30.0)
            self._assert_clean_video(out_aac, stats_aac["packets"], expect_audio=True)
        join_aac = [
            c for c in seen_cmds
            if Path(c[0]).stem == "ffmpeg" and Path(c[-1]).name == "joined.mp4"
        ]
        self.assertEqual(len(join_aac), 1)
        self.assertEqual(join_aac[0][join_aac[0].index("-c:a") + 1], "copy")
        self.assertNotIn("-/filter_complex", join_aac[0])
        self.assertNotIn("-filter_complex_script", join_aac[0])

        seen_cmds.clear()
        with tempfile.TemporaryDirectory() as d:
            out_multi = Path(d) / "multi_trim_aac.mp4"
            stats_multi = export_original_trimmed(
                [str(self.h264_gop)],
                str(out_multi),
                self.ff,
                [(1.2, 5.8), (8.2, 14.8)],
                repair_damage=True,
                deep_verify=False,
                mute_audio=False,
                audio_format="AAC",
                audio_bitrate="192k",
                preferred_encoder="libx264",
                run=spy_run,
                progress=lambda _msg: None,
                check_cancelled=lambda: None,
            )
            self.assertLess(abs(stats_multi["av_diff_ms"]), 30.0)
            self._assert_clean_video(out_multi, stats_multi["packets"], expect_audio=True)
        join_multi = [
            c for c in seen_cmds
            if Path(c[0]).stem == "ffmpeg" and Path(c[-1]).name == "joined.mp4"
        ]
        self.assertEqual(len(join_multi), 1)
        self.assertEqual(join_multi[0][join_multi[0].index("-c:a") + 1], "aac")
        self.assertIn("-/filter_complex", join_multi[0])
