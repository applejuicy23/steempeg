"""Pure-Python playback coordinator for Multi-Trim preview in MPV.

Drives chronological segment-to-segment preview transitions, gap skipping,
end-of-preview stopping, and ``Always Repeat`` wrapping without introducing any
Qt or libmpv dependency so transitions and edge cases can be unit-tested
deterministically.

Single-range Trim Mode (TM, ``len(segments) < 2``) intentionally remains a
no-op here so existing MPV ``ab_loop`` semantics stay untouched.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal, Sequence

from steempeg.core.trim_model import TrimSegment


@dataclass(frozen=True)
class PreviewAction:
    """Decision returned by ``MultiTrimPreviewController.evaluate``."""

    kind: Literal["none", "seek", "finish"] = "none"
    target_ms: float | None = None


class MultiTrimPreviewController:
    """Tracks Multi-Trim playback state across async MPV seeks and user scrubs."""

    # Lead before segment end to initiate the next transition cleanly.
    END_EPSILON_MS = 20.0
    # Touching / near-touching gaps <= 40ms play straight through without seek jitter.
    CONTIGUOUS_GAP_MS = 40.0
    # Timeout window while waiting for an async MPV seek to land.
    PENDING_SEEK_TIMEOUT_SEC = 0.65
    # Window around target_ms treated as successful seek arrival (tight pre-bound
    # prevents a pre-seek sample before a >40ms gap from looking "arrived").
    SEEK_EARLY_TOLERANCE_MS = 25.0
    SEEK_LATE_TOLERANCE_MS = 600.0

    def __init__(self) -> None:
        self._current_seg_idx: int | None = None
        self._pending_seek_target_ms: float | None = None
        self._pending_seek_seg_idx: int | None = None
        self._pending_seek_deadline: float = 0.0
        self._manual_gap_mode: bool = False
        self._finished: bool = False

    @property
    def is_finished(self) -> bool:
        return self._finished

    @property
    def in_manual_gap_mode(self) -> bool:
        return self._manual_gap_mode

    @property
    def current_segment_index(self) -> int | None:
        return self._current_seg_idx

    @classmethod
    def _seg_eps(cls, seg: TrimSegment) -> float:
        return min(cls.END_EPSILON_MS, max(1.0, seg.duration_ms * 0.1))

    def _clear_pending_seek(self) -> None:
        self._pending_seek_target_ms = None
        self._pending_seek_seg_idx = None
        self._pending_seek_deadline = 0.0

    def _arm_seek(self, target_ms: float, seg_idx: int, now: float) -> PreviewAction:
        self._pending_seek_target_ms = float(target_ms)
        self._pending_seek_seg_idx = int(seg_idx)
        self._pending_seek_deadline = now + self.PENDING_SEEK_TIMEOUT_SEC
        self._current_seg_idx = int(seg_idx)
        self._manual_gap_mode = False
        self._finished = False
        return PreviewAction("seek", float(target_ms))

    def reset(self) -> None:
        """Reset all playback tracking state."""
        self._current_seg_idx = None
        self._clear_pending_seek()
        self._manual_gap_mode = False
        self._finished = False

    def notify_segments_changed(self, segments: Sequence[TrimSegment]) -> None:
        """Invalidate stale segment indices after timeline edits or mode switches."""
        if len(segments) < 2:
            self.reset()
            return
        self._current_seg_idx = None
        self._clear_pending_seek()
        self._finished = False

    def notify_manual_seek(
        self,
        target_ms: float,
        segments: Sequence[TrimSegment],
    ) -> None:
        """Record an explicit user seek so MPV does not fight playhead placement."""
        self._clear_pending_seek()
        self._finished = False
        if len(segments) < 2:
            self._current_seg_idx = None
            self._manual_gap_mode = False
            return

        # Keep the current occurrence index when scrubbing inside a repeated segment.
        if (
            self._current_seg_idx is not None
            and 0 <= self._current_seg_idx < len(segments)
        ):
            cur = segments[self._current_seg_idx]
            if cur.start_ms <= target_ms < cur.end_ms - self._seg_eps(cur):
                self._manual_gap_mode = False
                return

        for idx, seg in enumerate(segments):
            eps = self._seg_eps(seg)
            if seg.start_ms <= target_ms < seg.end_ms - eps:
                self._current_seg_idx = idx
                self._manual_gap_mode = False
                return

        self._current_seg_idx = None
        self._manual_gap_mode = True

    def notify_restart_preview(
        self,
        target_ms: float,
        seg_idx: int = 0,
        *,
        now: float | None = None,
    ) -> None:
        """Arm tracking when restarting a finished Multi-Trim preview from segment 0."""
        t_now = time.monotonic() if now is None else float(now)
        self._finished = False
        self._manual_gap_mode = False
        self._arm_seek(target_ms, seg_idx, t_now)

    def evaluate(
        self,
        *,
        pos_ms: float,
        segments: Sequence[TrimSegment],
        is_playing: bool,
        at_eof: bool,
        repeat_enabled: bool,
        user_scrubbing: bool,
        now: float | None = None,
    ) -> PreviewAction:
        """Compute the next playback transition for chronological Multi-Trim segments."""
        if len(segments) < 2:
            self.reset()
            return PreviewAction("none")
        if user_scrubbing:
            return PreviewAction("none")

        t_now = time.monotonic() if now is None else float(now)

        # Wait for an in-flight automatic seek to settle before evaluating boundaries.
        if self._pending_seek_target_ms is not None:
            target = self._pending_seek_target_ms
            dest_idx = self._pending_seek_seg_idx
            dest_seg = (
                segments[dest_idx]
                if dest_idx is not None and 0 <= dest_idx < len(segments)
                else None
            )
            within_dest = (
                dest_seg is None
                or pos_ms < dest_seg.end_ms - self._seg_eps(dest_seg)
                or abs(pos_ms - target) <= self.SEEK_EARLY_TOLERANCE_MS
            )
            arrived = (
                (target - self.SEEK_EARLY_TOLERANCE_MS)
                <= pos_ms
                <= (target + self.SEEK_LATE_TOLERANCE_MS)
            ) and within_dest
            if arrived and not at_eof:
                self._clear_pending_seek()
                self._current_seg_idx = dest_idx
                self._manual_gap_mode = False
                return PreviewAction("none")
            if t_now < self._pending_seek_deadline:
                return PreviewAction("none")
            self._clear_pending_seek()

        if at_eof:
            if not self._manual_gap_mode:
                if repeat_enabled:
                    return self._arm_seek(segments[0].start_ms, 0, t_now)
                self._finished = True
                self._current_seg_idx = None
                return PreviewAction("finish", float(segments[-1].end_ms))
            return PreviewAction("none")

        if not is_playing:
            return PreviewAction("none")

        # Prefer the tracked step first so repeated/reordered sequences never jump
        # back to an earlier occurrence of the same segment.
        if (
            self._current_seg_idx is not None
            and 0 <= self._current_seg_idx < len(segments)
        ):
            cur = segments[self._current_seg_idx]
            cur_eps = self._seg_eps(cur)
            if cur.start_ms <= pos_ms < cur.end_ms - cur_eps:
                self._manual_gap_mode = False
                self._finished = False
                return PreviewAction("none")

        # Leaving the tracked segment at its end handle: advance, skip gap, wrap, or finish.
        if (
            self._current_seg_idx is not None
            and 0 <= self._current_seg_idx < len(segments)
        ):
            cur = segments[self._current_seg_idx]
            if pos_ms >= cur.end_ms - self._seg_eps(cur):
                nxt_idx = self._current_seg_idx + 1
                if nxt_idx < len(segments):
                    nxt = segments[nxt_idx]
                    gap_ms = nxt.start_ms - cur.end_ms
                    if (
                        0.0 <= gap_ms <= self.CONTIGUOUS_GAP_MS
                        and pos_ms < nxt.end_ms - self._seg_eps(nxt)
                    ):
                        self._current_seg_idx = nxt_idx
                        return PreviewAction("none")
                    return self._arm_seek(nxt.start_ms, nxt_idx, t_now)
                if repeat_enabled:
                    return self._arm_seek(segments[0].start_ms, 0, t_now)
                self._finished = True
                self._current_seg_idx = None
                return PreviewAction("finish", float(cur.end_ms))

        # Inside any segment (when no step is tracked yet): lock onto it.
        is_chronological = all(
            segments[i].end_ms <= segments[i + 1].start_ms
            for i in range(len(segments) - 1)
        )
        if is_chronological or self._current_seg_idx is None:
            for idx, seg in enumerate(segments):
                eps = self._seg_eps(seg)
                if seg.start_ms <= pos_ms < seg.end_ms - eps:
                    self._current_seg_idx = idx
                    self._manual_gap_mode = False
                    self._finished = False
                    return PreviewAction("none")

        # User sought into a gap intentionally: let playback advance without yanking back.
        if self._manual_gap_mode:
            return PreviewAction("none")

        # Playback is unpaused from outside any segment without manual gap lock.
        if is_chronological:
            for idx, seg in enumerate(segments):
                if pos_ms < seg.end_ms - self._seg_eps(seg):
                    return self._arm_seek(seg.start_ms, idx, t_now)
            if repeat_enabled:
                return self._arm_seek(segments[0].start_ms, 0, t_now)
            self._finished = True
            self._current_seg_idx = None
            return PreviewAction("finish", float(segments[-1].end_ms))

        return self._arm_seek(segments[0].start_ms, 0, t_now)
