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


if __name__ == "__main__":
    unittest.main()
