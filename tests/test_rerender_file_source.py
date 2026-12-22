"""Pure regression checks for file-backed render jobs."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from steempeg.render.queue import job_from_dict
from steempeg.render.target_size import clip_duration_and_height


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

    def test_target_size_uses_flat_media_duration_and_height(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "finished.mp4"
            source.write_bytes(b"media")
            from steempeg.render.queue import RenderJob, RenderJobSettings

            job = RenderJob(
                clip_path=str(source),
                game_name="Finished",
                clip_date="",
                clip_time="",
                game_icon_path="",
                settings=RenderJobSettings(),
            )
            with patch(
                "steempeg.render.multi_trim.probe_media_streams",
                return_value={
                    "video": {"duration": "12.5", "height": 1080},
                    "format": {"duration": "12.5"},
                },
            ):
                duration, height = clip_duration_and_height(job)
            self.assertEqual(duration, 12.5)
            self.assertEqual(height, 1080)


if __name__ == "__main__":
    unittest.main()
