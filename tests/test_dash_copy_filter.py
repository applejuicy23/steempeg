"""Tests for DASH_COPY_TIMESTAMP_FILTER first-packet handling."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from steempeg.core.dash.repair import DASH_COPY_TIMESTAMP_FILTER


class DashCopyTimestampFilterTest(unittest.TestCase):
    def test_first_packet_guarded_for_dts_and_pts(self) -> None:
        self.assertIn(r"dts=if(eq(N\,0)\,DTS\,", DASH_COPY_TIMESTAMP_FILTER)
        self.assertIn(r":pts=if(eq(N\,0)\,PTS\,", DASH_COPY_TIMESTAMP_FILTER)

    @unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg executable not available")
    def test_dash_stream_copy_produces_no_non_monotonic_dts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # The DASH muxer resolves fragment paths against forward slashes.
            # Backslashes can leave the generated fragments in the repo root.
            mpd = os.path.join(tmpdir, "session.mpd").replace(os.sep, "/")
            out = os.path.join(tmpdir, "out.mp4")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=2:size=320x240:rate=60",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
                    "-c:v",
                    "libx265",
                    "-c:a",
                    "aac",
                    "-f",
                    "dash",
                    mpd,
                ],
                cwd=tmpdir,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-fflags",
                    "+igndts",
                    "-i",
                    mpd,
                    "-c",
                    "copy",
                    "-bsf:v",
                    DASH_COPY_TIMESTAMP_FILTER,
                    "-y",
                    out,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout[-1000:])
            self.assertNotIn("non-monotonic dts", result.stdout.lower())

    @unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg executable not available")
    def test_dash_hevc_bframes_copy_without_igndts_has_no_non_monotonic_dts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mpd = os.path.join(tmpdir, "session.mpd").replace(os.sep, "/")
            out = os.path.join(tmpdir, "out.mp4")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=2:size=320x240:rate=60",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
                    "-c:v",
                    "libx265",
                    "-x265-params",
                    "bframes=2:keyint=30:min-keyint=30",
                    "-c:a",
                    "aac",
                    "-f",
                    "dash",
                    mpd,
                ],
                cwd=tmpdir,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-i",
                    mpd,
                    "-c",
                    "copy",
                    "-bsf:v",
                    DASH_COPY_TIMESTAMP_FILTER,
                    "-avoid_negative_ts",
                    "make_zero",
                    "-y",
                    out,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout[-1000:])
            self.assertNotIn("non-monotonic dts", result.stdout.lower())

    def test_direct_copy_omits_igndts_unless_initial_jump_present(self) -> None:
        from unittest import mock

        from steempeg.ui.render_thread import RenderThread

        def _capture_cmd(jump_value):
            captured: list[str] = []
            with tempfile.TemporaryDirectory() as tmpdir:
                mpd = os.path.join(tmpdir, "session_fixed.mpd")
                out = os.path.join(tmpdir, "out.mp4")
                worker = RenderThread(
                    [mpd],
                    "Direct Copy (Lossless, 1440p)",
                    out,
                    "ffmpeg",
                    tmpdir,
                    "libx265",
                    "22M",
                    "60 FPS (Original)",
                    False,
                    False,
                    "AAC",
                    192,
                    smart_renderer=False,
                )
                with (
                    mock.patch(
                        "steempeg.core.dash.health.initial_decode_timeline_jump",
                        return_value=jump_value,
                    ),
                    mock.patch.object(
                        worker,
                        "_run_encoded_part",
                        side_effect=lambda cmd, temp_mp4, **_kw: (
                            captured.append(cmd),
                            open(temp_mp4, "wb").close(),
                        ),
                    ),
                    mock.patch.object(
                        worker, "_can_publish_original_mp4", return_value=True
                    ),
                ):
                    worker._run_export("libx265", repair_fallback=False)
            return captured[0]

        self.assertNotIn("-fflags +igndts", _capture_cmd(None))
        self.assertIn("-fflags +igndts", _capture_cmd(5.0))


if __name__ == "__main__":
    unittest.main()
