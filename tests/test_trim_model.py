"""Automated tests for the v62 Multi-Trim model, Qt controller, and backward compatibility."""
from __future__ import annotations

import json
import math
import os
import tempfile
import unittest

from steempeg.core.trim_model import (
    PRIMARY_SEGMENT_COLOR,
    SEGMENT_COLOR_PALETTE,
    TrimModel,
    TrimSegment,
    TrimSnapshot,
    apply_snapshot_to_settings,
    snapshot_from_dict,
    snapshot_from_settings,
)
from steempeg.render.export_presets import preset_dict_to_settings, settings_to_preset_dict
from steempeg.render.queue import (
    RenderJob,
    RenderJobSettings,
    RenderQueue,
    load_queue_from_file,
    save_queue_to_file,
    settings_from_dict,
)


class TrimModelCoreTests(unittest.TestCase):
    """Pure-Python unit tests for TrimModel invariants, operations, and undo/redo."""

    def test_initial_state_is_off_and_empty(self) -> None:
        model = TrimModel(duration_ms=60_000)
        self.assertFalse(model.is_trim_mode)
        self.assertFalse(model.is_multi_trim)
        self.assertEqual(model.mode, "off")
        self.assertEqual(model.segments, ())
        self.assertIsNone(model.active_segment_id)
        self.assertIsNone(model.active_segment)
        self.assertEqual(model.sequence, ())
        self.assertEqual(model.total_duration_ms, 0)
        self.assertEqual(model.active_start_ms, 0)
        self.assertEqual(model.active_end_ms, 0)
        self.assertFalse(model.can_undo)
        self.assertFalse(model.can_redo)

    def test_enable_default_tm_behavior_and_primary_color(self) -> None:
        model = TrimModel(duration_ms=30_000)
        seg = model.enable_default(anchor_ms=5_000)
        self.assertIsNotNone(seg)
        assert seg is not None
        self.assertTrue(model.is_trim_mode)
        self.assertFalse(model.is_multi_trim)
        self.assertEqual(model.mode, "tm")
        self.assertEqual(seg.start_ms, 5_000)
        self.assertEqual(seg.end_ms, 15_000)
        self.assertEqual(seg.color, PRIMARY_SEGMENT_COLOR)
        self.assertEqual(model.active_segment_id, seg.id)
        self.assertEqual(model.sequence, (seg.id,))
        self.assertEqual(model.primary_start_ms, 5_000)
        self.assertEqual(model.primary_end_ms, 15_000)

        # Anchor near the end still produces a valid min-length segment.
        seg2 = model.enable_default(anchor_ms=29_900)
        self.assertIsNotNone(seg2)
        assert seg2 is not None
        self.assertEqual(seg2.end_ms, 30_000)
        self.assertEqual(seg2.duration_ms, model.effective_min_segment_ms)

    def test_add_multiple_segments_deterministic_order_and_palette(self) -> None:
        model = TrimModel(duration_ms=60_000)
        s1 = model.add_segment(20_000, 30_000)
        s2 = model.add_segment(5_000, 12_000)
        s3 = model.add_segment(40_000, 50_000)
        self.assertIsNotNone(s1)
        self.assertIsNotNone(s2)
        self.assertIsNotNone(s3)
        assert s1 and s2 and s3

        self.assertTrue(model.is_multi_trim)
        self.assertEqual(model.mode, "ta")
        # Segments sorted chronologically regardless of insertion order.
        self.assertEqual([s.id for s in model.segments], [s2.id, s1.id, s3.id])
        self.assertEqual(model.sequence, (s2.id, s1.id, s3.id))
        # First added segment gets yellow-orange; #2 and #3 get distinct palette colors.
        self.assertEqual(s1.color, PRIMARY_SEGMENT_COLOR)
        self.assertIn(s2.color, SEGMENT_COLOR_PALETTE)
        self.assertIn(s3.color, SEGMENT_COLOR_PALETTE)
        self.assertNotEqual(s2.color, s3.color)
        self.assertEqual(model.total_duration_ms, 10_000 + 7_000 + 10_000)

    def test_add_segment_auto_gap_and_non_overlap_rules(self) -> None:
        model = TrimModel(duration_ms=40_000)
        s1 = model.add_segment(10_000, 20_000)
        assert s1 is not None

        # Adding inside an existing range is rejected.
        self.assertIsNone(model.add_segment(15_000))
        self.assertIsNone(model.add_segment(12_000, 18_000, clamp=True))
        self.assertIsNone(model.add_segment(12_000, 18_000, clamp=False))

        # Overlapping with clamp=False is rejected with explicit validation message.
        ok, reason = model.validate_new_range(5_000, 15_000)
        self.assertFalse(ok)
        self.assertIn("overlap", reason.lower())
        self.assertIsNone(model.add_segment(5_000, 15_000, clamp=False))

        # Overlapping with clamp=True clamps cleanly to neighbor boundary (end_i == start_{i+1}).
        s_left = model.add_segment(5_000, 15_000, clamp=True)
        assert s_left is not None
        self.assertEqual((s_left.start_ms, s_left.end_ms), (5_000, 10_000))

        # Touching boundary on the right side (start == prev.end) is valid!
        s_right = model.add_segment(20_000, 25_000, clamp=True)
        assert s_right is not None
        self.assertEqual((s_right.start_ms, s_right.end_ms), (20_000, 25_000))

        # Auto-length add in free gap after s_right clamps to clip end.
        s_tail = model.add_segment(36_000, None, preferred_length_ms=10_000)
        assert s_tail is not None
        self.assertEqual((s_tail.start_ms, s_tail.end_ms), (36_000, 40_000))

        # Strict non-overlap invariant across all segments.
        for left, right in zip(model.segments, model.segments[1:]):
            self.assertLessEqual(left.end_ms, right.start_ms)

    def test_update_segment_clamps_against_neighbors_and_rejects_unclamped_overlap(self) -> None:
        model = TrimModel(duration_ms=50_000)
        s1 = model.add_segment(0, 10_000)
        s2 = model.add_segment(15_000, 25_000)
        s3 = model.add_segment(30_000, 40_000)
        assert s1 and s2 and s3

        self.assertEqual(model.neighbor_bounds(s2.id), (10_000, 30_000))

        # Clamped edit stops at neighbor edges without overlapping.
        updated = model.update_segment(s2.id, start_ms=5_000, end_ms=35_000, clamp=True)
        assert updated is not None
        self.assertEqual((updated.start_ms, updated.end_ms), (10_000, 30_000))
        self.assertEqual(updated.id, s2.id)

        # Unclamped edit exceeding neighbor fails without mutating.
        self.assertIsNone(model.update_segment(s2.id, start_ms=9_999, clamp=False))
        self.assertEqual(model.get_segment(s2.id).start_ms, 10_000)  # type: ignore[union-attr]

        # Single-handle drag cannot collapse below min_segment_ms.
        shrunk = model.update_segment(s2.id, start_ms=29_900, clamp=True)
        assert shrunk is not None
        self.assertEqual(shrunk.duration_ms, model.effective_min_segment_ms)
        self.assertEqual(shrunk.end_ms, 30_000)

    def test_split_segment_preserves_left_id_and_updates_sequence(self) -> None:
        model = TrimModel(duration_ms=40_000)
        s1 = model.add_segment(5_000, 25_000, label="Boss fight")
        assert s1 is not None

        # Cannot split too close to either edge (< min_segment_ms).
        self.assertIsNone(model.split_segment(s1.id, 5_200))
        self.assertIsNone(model.split_segment(s1.id, 24_800))

        # Custom sequence with repeat should expand both occurrences on split.
        self.assertTrue(model.set_sequence([s1.id, s1.id]))
        parts = model.split_segment(s1.id, 15_000)
        self.assertIsNotNone(parts)
        assert parts is not None
        left, right = parts

        self.assertEqual(left.id, s1.id)
        self.assertEqual(left.color, s1.color)
        self.assertEqual(left.label, "Boss fight")
        self.assertEqual((left.start_ms, left.end_ms), (5_000, 15_000))

        self.assertNotEqual(right.id, left.id)
        self.assertEqual((right.start_ms, right.end_ms), (15_000, 25_000))
        self.assertEqual(model.active_segment_id, right.id)
        self.assertEqual(model.sequence, (left.id, right.id, left.id, right.id))

    def test_remove_segment_active_fallback_and_auto_disable(self) -> None:
        model = TrimModel(duration_ms=60_000)
        s1 = model.add_segment(0, 10_000)
        s2 = model.add_segment(15_000, 25_000)
        s3 = model.add_segment(30_000, 40_000)
        assert s1 and s2 and s3

        # Active selection is independent of playback position; stale IDs are rejected.
        self.assertTrue(model.set_active_segment(s2.id))
        self.assertEqual(model.active_segment_id, s2.id)
        self.assertFalse(model.set_active_segment("nonexistent-id"))
        self.assertEqual(model.active_segment_id, s2.id)

        # Removing active middle segment falls back to next segment (s3).
        self.assertTrue(model.remove_segment(s2.id))
        self.assertEqual(model.active_segment_id, s3.id)

        # Removing active last segment falls back to previous (s1).
        self.assertTrue(model.remove_segment(s3.id))
        self.assertEqual(model.active_segment_id, s1.id)
        self.assertEqual(model.mode, "tm")

        # Removing the last remaining segment cleanly disables trim mode.
        self.assertTrue(model.remove_segment(s1.id))
        self.assertFalse(model.is_trim_mode)
        self.assertIsNone(model.active_segment_id)
        self.assertEqual(model.segments, ())
        self.assertEqual(model.sequence, ())

        # Removing stale ID returns False safely.
        self.assertFalse(model.remove_segment(s1.id))

    def test_active_playhead_snapping_uno_reverse_and_neighbor_bounds(self) -> None:
        model = TrimModel(duration_ms=60_000)
        s1 = model.add_segment(10_000, 20_000)
        assert s1 is not None

        # TM UNO reversal forward on ✂1 when playhead >= end.
        shifted = model.set_active_start_to(30_000, uno_reverse=True)
        assert shifted is not None
        self.assertEqual((shifted.start_ms, shifted.end_ms), (30_000, 40_000))

        # TM UNO reversal backward on ✂2 when playhead <= start.
        shifted_back = model.set_active_end_to(15_000, uno_reverse=True)
        assert shifted_back is not None
        self.assertEqual((shifted_back.start_ms, shifted_back.end_ms), (5_000, 15_000))

        # Multi-Trim: neighbor prevents active segment from crossing into neighbor.
        s2 = model.add_segment(20_000, 30_000)
        assert s2 is not None
        self.assertTrue(model.set_active_segment(s1.id))
        clamped = model.set_active_start_to(25_000, uno_reverse=True)
        assert clamped is not None
        self.assertLessEqual(clamped.end_ms, s2.start_ms)

    def test_v63_sequence_order_and_repeats_without_ui(self) -> None:
        model = TrimModel(duration_ms=60_000)
        s1 = model.add_segment(0, 5_000)
        s2 = model.add_segment(10_000, 18_000)
        assert s1 and s2

        self.assertTrue(model.set_sequence([s2.id, s1.id, s2.id]))
        ordered = model.ordered_segments()
        self.assertEqual([s.id for s in ordered], [s2.id, s1.id, s2.id])
        self.assertEqual(model.total_duration_ms, 8_000 + 5_000 + 8_000)
        self.assertEqual(
            model.snapshot.range_tuples_ms(),
            [(10_000, 18_000), (0, 5_000), (10_000, 18_000)],
        )

        # Unknown segment ID in sequence is rejected.
        self.assertFalse(model.set_sequence([s1.id, "stale-id"]))
        self.assertFalse(model.set_sequence([]))

        # Reset returns to timeline order.
        self.assertTrue(model.reset_sequence())
        self.assertEqual(model.sequence, (s1.id, s2.id))

    def test_undo_redo_transactions_and_duration_shrink_safety(self) -> None:
        model = TrimModel(duration_ms=60_000, max_history=5)
        s1 = model.enable_default(anchor_ms=5_000)
        assert s1 is not None
        self.assertTrue(model.can_undo)
        self.assertFalse(model.can_redo)

        # Simulate a 30-frame handle drag inside one edit transaction -> ONE undo step.
        model.begin_edit()
        for step in range(1, 31):
            model.update_segment(s1.id, end_ms=15_000 + step * 100, record_undo=False)
        self.assertTrue(model.commit_edit())
        self.assertEqual(model.active_end_ms, 18_000)

        # Single undo jumps straight back to pre-drag 15_000.
        self.assertTrue(model.undo())
        self.assertEqual(model.active_end_ms, 15_000)
        self.assertTrue(model.can_redo)

        # Redo restores 18_000.
        self.assertTrue(model.redo())
        self.assertEqual(model.active_end_ms, 18_000)

        # Cancel edit rolls back without creating history.
        model.begin_edit()
        model.update_segment(s1.id, end_ms=25_000, record_undo=False)
        self.assertEqual(model.active_end_ms, 25_000)
        self.assertTrue(model.cancel_edit())
        self.assertEqual(model.active_end_ms, 18_000)

        # New mutation clears redo stack.
        self.assertTrue(model.undo())
        self.assertTrue(model.can_redo)
        model.add_segment(30_000, 40_000)
        self.assertFalse(model.can_redo)

        # Shrink clip duration -> out-of-range segment is dropped and undo stays bounded!
        model.set_duration(20_000)
        self.assertEqual(len(model.segments), 1)
        self.assertLessEqual(model.segments[0].end_ms, 20_000)
        # Even if redo/undo restores a snapshot that had >20_000ms, it is clamped safely.
        self.assertTrue(model.undo())
        for seg in model.segments:
            self.assertLessEqual(seg.end_ms, 20_000)
        self.assertTrue(model.redo())
        for seg in model.segments:
            self.assertLessEqual(seg.end_ms, 20_000)

    def test_invalid_inputs_short_clips_and_corrupted_dicts(self) -> None:
        # Zero duration rejects range creation cleanly.
        empty = TrimModel(duration_ms=0)
        self.assertIsNone(empty.enable_default(0))
        self.assertIsNone(empty.add_segment(0, 1_000))

        # Very short clip (< 500ms) caps effective_min_segment_ms safely.
        tiny = TrimModel(duration_ms=300)
        self.assertEqual(tiny.effective_min_segment_ms, 300)
        seg = tiny.enable_default(anchor_ms=100)
        assert seg is not None
        self.assertEqual((seg.start_ms, seg.end_ms), (0, 300))

        # NaN / Inf / inverted / negative values never corrupt state.
        model = TrimModel(duration_ms=30_000)
        self.assertIsNone(model.set_single_range(math.nan, 5_000))
        self.assertIsNone(model.set_single_range(5_000, math.inf))
        self.assertIsNone(model.set_single_range(10_000, 5_000))
        self.assertIsNone(model.add_segment(math.nan, 10_000))
        self.assertIsNone(model.add_segment(10_000, 10_000))
        self.assertFalse(model.is_trim_mode)

        # Corrupted dict with overlaps, duplicate IDs, and stale sequence entries sanitizes cleanly.
        snap = snapshot_from_dict(
            {
                "is_trim_mode": True,
                "trim_ranges": [
                    {"id": "dup", "start_ms": 15_000, "end_ms": 25_000, "color": "not-a-color"},
                    {"id": "dup", "start_ms": 5_000, "end_ms": 18_000, "color": "#2dd4bf"},
                    {"id": "bad", "start_ms": 20_000, "end_ms": 10_000},
                    {"id": "oob", "start_ms": 50_000, "end_ms": 60_000},
                ],
                "trim_sequence": ["stale", "dup"],
                "active_segment_id": "stale",
            },
            duration_ms=30_000,
        )
        self.assertTrue(snap.is_trim_mode)
        self.assertEqual(len(snap.segments), 2)
        self.assertLessEqual(snap.segments[0].end_ms, snap.segments[1].start_ms)
        self.assertNotEqual(snap.segments[0].id, snap.segments[1].id)
        self.assertIn(snap.active_segment_id, {s.id for s in snap.segments})
        self.assertTrue(all(sid in {s.id for s in snap.segments} for sid in snap.sequence))


class TrimSerializationAndQueueCompatTests(unittest.TestCase):
    """Verify backward compatibility with legacy queue.json, RenderJobSettings, and presets."""

    def test_legacy_v61_settings_dict_loads_as_single_tm_snapshot(self) -> None:
        legacy = {
            "quality_text": "Original",
            "is_trim_mode": True,
            "trim_start_ms": 4_000,
            "trim_end_ms": 14_000,
        }
        settings = settings_from_dict(legacy)
        self.assertTrue(settings.is_trim_mode)
        self.assertEqual(settings.trim_start_ms, 4_000)
        self.assertEqual(settings.trim_end_ms, 14_000)
        self.assertEqual(settings.trim_ranges, [])

        snap = snapshot_from_settings(settings)
        self.assertEqual(snap.mode, "tm")
        self.assertEqual(snap.range_tuples_ms(), [(4_000, 14_000)])

    def test_multi_trim_round_trip_through_render_queue_json_and_export_presets(self) -> None:
        model = TrimModel(duration_ms=90_000)
        s1 = model.add_segment(2_000, 12_000)
        s2 = model.add_segment(25_000, 40_000)
        assert s1 and s2
        model.set_sequence([s2.id, s1.id])

        settings = RenderJobSettings(quality_text="1080p", fps_text="60 FPS")
        apply_snapshot_to_settings(settings, model.snapshot)
        self.assertTrue(settings.is_trim_mode)
        # Legacy scalars mirror primary (first timeline) segment.
        self.assertEqual((settings.trim_start_ms, settings.trim_end_ms), (2_000, 12_000))
        self.assertEqual(len(settings.trim_ranges), 2)
        self.assertEqual(settings.trim_sequence, [s2.id, s1.id])

        # Export presets MUST strip clip-specific Multi-Trim fields.
        preset_dict = settings_to_preset_dict(settings)
        self.assertNotIn("trim_ranges", preset_dict)
        self.assertNotIn("trim_sequence", preset_dict)
        self.assertNotIn("is_trim_mode", preset_dict)
        restored_preset = preset_dict_to_settings(
            {
                **preset_dict,
                "trim_ranges": settings.trim_ranges,
                "trim_sequence": settings.trim_sequence,
            }
        )
        self.assertEqual(restored_preset.trim_ranges, [])
        self.assertEqual(restored_preset.trim_sequence, [])

        # Queue JSON save/load round-trip preserves Multi-Trim and sequence.
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "clip_12345_20261209_120000")
            os.makedirs(clip_dir)
            queue_path = os.path.join(tmp, "queue.json")
            queue = RenderQueue()
            queue.add(
                RenderJob(
                    clip_path=clip_dir,
                    game_name="Test Game",
                    clip_date="2026-12-09",
                    clip_time="12:00",
                    game_icon_path="",
                    settings=settings,
                )
            )
            save_queue_to_file(queue_path, queue)
            loaded = load_queue_from_file(queue_path)
            self.assertEqual(len(loaded), 1)
            loaded_snap = snapshot_from_settings(loaded.jobs[0].settings)
            self.assertEqual(loaded_snap.mode, "ta")
            self.assertEqual(loaded_snap.sequence, (s2.id, s1.id))
            self.assertEqual(
                loaded_snap.range_tuples_ms(),
                [(25_000, 40_000), (2_000, 12_000)],
            )

            # Corrupt trim_ranges type in JSON degrades safely instead of crashing.
            with open(queue_path, encoding="utf-8") as handle:
                raw = json.load(handle)
            raw[0]["settings"]["trim_ranges"] = "corrupted"
            raw[0]["settings"]["trim_sequence"] = 12345
            with open(queue_path, "w", encoding="utf-8") as handle:
                json.dump(raw, handle)
            recovered = load_queue_from_file(queue_path)
            self.assertEqual(len(recovered), 1)
            rec_snap = snapshot_from_settings(recovered.jobs[0].settings)
            self.assertEqual(rec_snap.mode, "tm")
            self.assertEqual(rec_snap.range_tuples_ms(), [(2_000, 12_000)])


class QtTrimControllerAndTimelineTests(unittest.TestCase):
    """Offscreen Qt tests for TrimStateController signals and TimelineCanvas compatibility."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_controller_signals_and_undo_redo_notifications(self) -> None:
        from steempeg.ui.player.trim_controller import TrimStateController

        ctrl = TrimStateController(duration_ms=40_000)
        events: dict[str, list] = {
            "state": [],
            "segments": [],
            "active": [],
            "mode": [],
            "history": [],
            "legacy": [],
        }
        ctrl.state_changed.connect(events["state"].append)
        ctrl.segments_changed.connect(events["segments"].append)
        ctrl.active_segment_changed.connect(events["active"].append)
        ctrl.trim_mode_changed.connect(events["mode"].append)
        ctrl.history_changed.connect(lambda u, r: events["history"].append((u, r)))
        ctrl.legacy_trim_changed.connect(lambda s, e: events["legacy"].append((s, e)))

        s1 = ctrl.enable_default(anchor_ms=2_000)
        assert s1 is not None
        self.assertEqual(events["mode"], [True])
        self.assertEqual(events["active"], [s1.id])
        self.assertEqual(events["legacy"], [(2_000, 12_000)])
        self.assertEqual(events["history"][-1], (True, False))

        s2 = ctrl.add_segment(20_000, 28_000)
        assert s2 is not None
        self.assertEqual(events["active"][-1], s2.id)
        self.assertEqual(events["legacy"][-1], (20_000, 28_000))

        # Selecting active segment emits active_segment_changed + state_changed,
        # without firing legacy_trim_changed.
        legacy_count = len(events["legacy"])
        self.assertTrue(ctrl.set_active_segment(s1.id))
        self.assertEqual(events["active"][-1], s1.id)
        self.assertEqual(len(events["legacy"]), legacy_count)

        # Undo restores single segment and updates history signal.
        self.assertTrue(ctrl.undo())
        self.assertEqual(len(ctrl.segments), 1)
        self.assertEqual(events["history"][-1], (True, True))

        # Disabling emits mode=False.
        self.assertTrue(ctrl.disable())
        self.assertEqual(events["mode"][-1], False)

    def test_timeline_canvas_backward_compatible_tm_and_legacy_setters(self) -> None:
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        widget = CustomTimelineWidget()
        try:
            widget.set_duration(60_000)
            legacy_emits: list[tuple[int, int]] = []
            state_emits: list[TrimSnapshot] = []
            widget.trim_changed.connect(lambda s, e: legacy_emits.append((s, e)))
            widget.trim_state_changed.connect(state_emits.append)

            # Standard TM enable/disable flow.
            widget.canvas.visual_ms = 8_000.0
            widget.enable_trim_mode()
            self.assertTrue(widget.is_trim_mode)
            self.assertEqual(int(widget.trim_start_ms), 8_000)
            self.assertEqual(int(widget.trim_end_ms), 18_000)
            self.assertEqual(legacy_emits, [(8_000, 18_000)])
            self.assertTrue(len(state_emits) >= 1)

            widget.disable_trim_mode()
            self.assertFalse(widget.is_trim_mode)
            self.assertEqual(int(widget.trim_start_ms), 0)
            self.assertEqual(int(widget.trim_end_ms), 0)

            # Legacy sequential property assignment (used by deck_actions / older paths).
            canvas = widget.canvas
            canvas.is_trim_mode = True
            canvas.trim_start_ms = 10_000.0
            canvas.trim_end_ms = 22_000.0
            self.assertTrue(widget.is_trim_mode)
            self.assertEqual(int(widget.trim_start_ms), 10_000)
            self.assertEqual(int(widget.trim_end_ms), 22_000)
            self.assertEqual(len(widget.trim_model.segments), 1)

            # Legacy UNO-reversal sequential write: end <= old_start, then start = end - duration.
            canvas.trim_end_ms = 6_000.0
            canvas.trim_start_ms = 1_000.0
            self.assertEqual(int(widget.trim_start_ms), 1_000)
            self.assertEqual(int(widget.trim_end_ms), 6_000)
        finally:
            widget.canvas.fps_timer.stop()
            widget.close()
            widget.deleteLater()


if __name__ == "__main__":
    unittest.main()
