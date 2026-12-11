"""Unit tests for Steam DASH manifest patching and legacy recovered MPD upgrades."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from steempeg.core.dash import discovery, repair


def _make_init_bytes(timescale: int = 1000000) -> bytes:
    """Build minimal bytes containing an mdhd v0 box >= 100 bytes."""
    payload = b"\x00" * 12 + int(timescale).to_bytes(4, "big")
    return (b"ftyp" + b"\x00" * 16 + b"mdhd" + payload).ljust(128, b"\x00")


def _make_chunk_bytes(base_decode_time: int) -> bytes:
    """Build minimal bytes containing a tfdt v1 box."""
    return b"moof" + b"\x00" * 8 + b"tfdt" + b"\x01\x00\x00\x00" + int(base_decode_time).to_bytes(
        8, "big"
    )


class DashRepairTests(unittest.TestCase):
    """Tests for upgrade_recovered_manifest, find_mpd_paths, and recover_orphaned_clip."""

    def test_upgrade_recovered_manifest_rewrites_legacy_in_place_idempotently(self) -> None:
        """Legacy recovered MPDs gain SegmentTimeline & PTO in place without session_fixed."""
        legacy_mpd = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
            'profiles="urn:mpeg:dash:profile:isoff-live:2011" '
            'type="static" mediaPresentationDuration="PT3.0S">\n'
            '  <Period id="0" start="PT0.000S">\n'
            '    <AdaptationSet id="0" contentType="video" segmentAlignment="true">\n'
            '      <Representation id="0" bandwidth="10000000" mimeType="video/mp4">\n'
            '        <SegmentTemplate timescale="1000" duration="3000" startNumber="28" '
            'initialization="init-stream0.m4s" media="chunk-stream0-$Number%05d$.m4s" />\n'
            '      </Representation>\n'
            '    </AdaptationSet>\n'
            '  </Period>\n'
            '</MPD>'
        )

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "init-stream0.m4s"), "wb") as f:
                f.write(_make_init_bytes(1000000))
            with open(os.path.join(tmp, "chunk-stream0-00028.m4s"), "wb") as f:
                f.write(_make_chunk_bytes(81019000))
            recovered_path = os.path.join(tmp, "session_recovered.mpd")
            with open(recovered_path, "w", encoding="utf-8") as f:
                f.write(legacy_mpd)

            out_path = repair.upgrade_recovered_manifest(recovered_path)
            self.assertEqual(out_path, recovered_path)
            self.assertFalse(os.path.exists(os.path.join(tmp, "session_fixed.mpd")))

            with open(recovered_path, "r", encoding="utf-8") as f:
                upgraded = f.read()
            self.assertIn('<Period id="0" start="PT0S">', upgraded)
            self.assertIn('presentationTimeOffset="81019"', upgraded)
            self.assertIn(
                '<SegmentTimeline><S t="81019" d="3000" r="0"/></SegmentTimeline>',
                upgraded,
            )

            # Second call hits fast-path and does not re-glob chunks.
            with patch.object(repair, "_stream_chunk_numbers", side_effect=AssertionError("glob")):
                out_again = repair.upgrade_recovered_manifest(recovered_path)
            self.assertEqual(out_again, recovered_path)

    def test_find_mpd_paths_upgrades_recovered_manifest(self) -> None:
        """find_mpd_paths invokes upgrade_recovered_manifest for recovered-only folders."""
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "clip_123")
            os.makedirs(clip_dir)
            recovered_path = os.path.join(clip_dir, "session_recovered.mpd")
            with open(recovered_path, "w", encoding="utf-8") as f:
                f.write("<MPD/>")

            with patch.object(
                discovery.repair,
                "upgrade_recovered_manifest",
                return_value=recovered_path,
            ) as mock_upgrade:
                paths = discovery.find_mpd_paths(tmp)

            mock_upgrade.assert_called_once_with(recovered_path)
            self.assertEqual(paths, [recovered_path])

    def test_recover_orphaned_clip_writes_segment_timeline_and_pto(self) -> None:
        """recover_orphaned_clip includes presentationTimeOffset and anchored SegmentTimeline."""
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "init-stream0.m4s"), "wb") as f:
                f.write(_make_init_bytes(1000000))
            with open(os.path.join(tmp, "chunk-stream0-00028.m4s"), "wb") as f:
                f.write(_make_chunk_bytes(81019000))
            with open(os.path.join(tmp, "init-stream1.m4s"), "wb") as f:
                f.write(_make_init_bytes(48000))
            with open(os.path.join(tmp, "chunk-stream1-00028.m4s"), "wb") as f:
                f.write(_make_chunk_bytes(3888912))

            out_path = repair.recover_orphaned_clip(tmp)
            self.assertIsNotNone(out_path)
            with open(out_path, "r", encoding="utf-8") as f:
                content = f.read()

            self.assertIn('presentationTimeOffset="81019"', content)
            self.assertIn(
                '<SegmentTimeline><S t="81019" d="3000" r="0"/></SegmentTimeline>',
                content,
            )
            self.assertIn('presentationTimeOffset="3888912"', content)
            self.assertIn(
                '<SegmentTimeline><S t="3888912" d="144000" r="0"/></SegmentTimeline>',
                content,
            )


if __name__ == "__main__":
    unittest.main()
