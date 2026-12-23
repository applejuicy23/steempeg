"""Centralized Multi-Trim data model with persistent segment IDs and undo/redo.

This module is pure Python (no Qt dependency) and serves as the single source
of truth for both single-range Trim Mode (TM) and multi-range Trim Advanced
(TA).  Each segment carries a persistent ``id`` and a non-overlapping
``[start_ms, end_ms]`` interval sorted in timeline order (``end_i <= start_{i+1}``).

An independent ``sequence`` tuple of segment IDs is maintained alongside the
timeline segments so future v63 Sequence Rendering (reordering and repeats) can
build directly on the same model without migrating saved state.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

# Minimum allowed length of a single trim segment in milliseconds.
# Matches the 0.5s short-segment floor validated in v62 FFmpeg experiments.
DEFAULT_MIN_SEGMENT_MS = 500

# Default span created when enabling Trim Mode or inserting a new range.
DEFAULT_SEGMENT_LENGTH_MS = 10_000

# Default bounded undo/redo stack depth.
DEFAULT_MAX_HISTORY = 100

# Signature yellow-orange for segment #1 (matches TimelineCanvas.trim_handle_color).
PRIMARY_SEGMENT_COLOR = "#ffcc00"

# Curated contrasting palette for segments #2+ — avoids #ffcc00 yellow-orange
# and the #b29ae7 purple progress track.
SEGMENT_COLOR_PALETTE: tuple[str, ...] = (
    "#2dd4bf",  # teal
    "#fb7185",  # coral
    "#38bdf8",  # sky
    "#a3e635",  # lime
    "#fb923c",  # peach
    "#34d399",  # mint
    "#22d3ee",  # cyan
    "#f472b6",  # rose
)


def _new_segment_id() -> str:
    """Return a short, collision-resistant persistent segment identifier."""
    return uuid.uuid4().hex[:12]


def _parse_finite_ms(value: Any) -> int | None:
    """Coerce a timestamp to an integer millisecond value, or ``None`` if invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return int(round(num))


def _sanitize_color(color: Any, fallback: str = PRIMARY_SEGMENT_COLOR) -> str:
    """Return a normalized ``#rrggbb`` hex string or *fallback*."""
    if isinstance(color, str):
        cleaned = color.strip()
        if len(cleaned) == 7 and cleaned.startswith("#"):
            hex_part = cleaned[1:]
            if all(ch in "0123456789abcdefABCDEF" for ch in hex_part):
                return cleaned.lower()
    return fallback


def format_trim_ms(ms: int | float, *, force_hours: bool = False) -> str:
    """Format milliseconds as ``MM:SS.mmm`` or ``HH:MM:SS.mmm``."""
    parsed = _parse_finite_ms(ms)
    total_ms = max(0, parsed or 0)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    if hours > 0 or force_hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def parse_trim_ms(text: str) -> int | None:
    """Parse ``MM:SS.mmm``, ``HH:MM:SS.mmm``, plain seconds, or ``NNNms`` into ms."""
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned or cleaned.startswith("-"):
        return None
    normalized = cleaned.replace(",", ".")
    lower = normalized.lower()
    if lower.endswith("ms"):
        raw_ms = lower[:-2].strip()
        if not raw_ms or raw_ms.startswith(("-", "+")):
            return None
        try:
            val = float(raw_ms)
        except ValueError:
            return None
        if not math.isfinite(val) or val < 0:
            return None
        return int(round(val))

    if ":" in normalized:
        parts = [p.strip() for p in normalized.split(":")]
        if len(parts) == 2:
            m_str, s_str = parts
            if not m_str.isdigit() or not s_str or s_str.startswith(("-", "+")):
                return None
            try:
                seconds = float(s_str)
            except ValueError:
                return None
            if not math.isfinite(seconds) or seconds < 0.0 or seconds >= 60.0:
                return None
            total_ms = (int(m_str) * 60.0 + seconds) * 1000.0
            return int(round(total_ms))
        if len(parts) == 3:
            h_str, m_str, s_str = parts
            if (
                not h_str.isdigit()
                or not m_str.isdigit()
                or not s_str
                or s_str.startswith(("-", "+"))
            ):
                return None
            minutes = int(m_str)
            if minutes >= 60:
                return None
            try:
                seconds = float(s_str)
            except ValueError:
                return None
            if not math.isfinite(seconds) or seconds < 0.0 or seconds >= 60.0:
                return None
            total_ms = ((int(h_str) * 3600.0) + (minutes * 60.0) + seconds) * 1000.0
            return int(round(total_ms))
        return None

    if normalized.startswith("+"):
        return None
    try:
        seconds = float(normalized)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0.0:
        return None
    return int(round(seconds * 1000.0))


@dataclass(frozen=True)
class TrimSegment:
    """An immutable, non-empty trim range on a clip timeline."""

    id: str
    start_ms: int
    end_ms: int
    color: str = PRIMARY_SEGMENT_COLOR
    label: str = ""

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def contains(self, ms: float) -> bool:
        """True when *ms* falls within ``[start_ms, end_ms]``."""
        parsed = _parse_finite_ms(ms)
        if parsed is None:
            return False
        return self.start_ms <= parsed <= self.end_ms

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dictionary."""
        data: dict[str, Any] = {
            "id": self.id,
            "start_ms": int(self.start_ms),
            "end_ms": int(self.end_ms),
            "color": self.color,
        }
        if self.label:
            data["label"] = self.label
        return data

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any] | None,
        *,
        fallback_color: str = PRIMARY_SEGMENT_COLOR,
    ) -> TrimSegment | None:
        """Deserialize a segment dict, returning ``None`` if timestamps are invalid."""
        if not isinstance(data, Mapping):
            return None
        start_ms = _parse_finite_ms(data.get("start_ms"))
        end_ms = _parse_finite_ms(data.get("end_ms"))
        if start_ms is None or end_ms is None:
            return None
        if start_ms < 0:
            start_ms = 0
        if end_ms <= start_ms:
            return None
        raw_id = data.get("id")
        seg_id = str(raw_id).strip() if raw_id is not None else ""
        if not seg_id:
            seg_id = _new_segment_id()
        color = _sanitize_color(data.get("color"), fallback=fallback_color)
        raw_label = data.get("label")
        label = str(raw_label).strip() if isinstance(raw_label, str) else ""
        return cls(
            id=seg_id,
            start_ms=start_ms,
            end_ms=end_ms,
            color=color,
            label=label,
        )


EXPORT_MODE_JOINED = "joined"
EXPORT_MODE_SEPARATE = "separate"


def normalize_export_mode(value: object) -> str:
    """Normalize Multi-Trim export mode to ``'joined'`` or ``'separate'``."""
    return (
        EXPORT_MODE_SEPARATE
        if str(value or "").strip().lower() == EXPORT_MODE_SEPARATE
        else EXPORT_MODE_JOINED
    )


@dataclass(frozen=True)
class TrimSnapshot:
    """Immutable snapshot of the entire Multi-Trim state for undo/redo & sync."""

    enabled: bool = False
    segments: tuple[TrimSegment, ...] = ()
    active_segment_id: str | None = None
    sequence: tuple[str, ...] = ()
    export_mode: str = EXPORT_MODE_JOINED

    @property
    def is_trim_mode(self) -> bool:
        return bool(self.enabled and self.segments)

    @property
    def is_multi_trim(self) -> bool:
        return bool(self.enabled and len(self.segments) >= 2)

    @property
    def has_custom_sequence(self) -> bool:
        return (
            self.is_trim_mode
            and bool(self.segments)
            and self.sequence != tuple(seg.id for seg in self.segments)
        )

    @property
    def has_multi_step_sequence(self) -> bool:
        return self.is_trim_mode and len(self.ordered_segments()) >= 2

    @property
    def is_separate_export(self) -> bool:
        return self.is_trim_mode and self.export_mode == EXPORT_MODE_SEPARATE

    def sequence_positions_for(self, segment_id: str) -> tuple[int, ...]:
        """Return 1-based step indices where *segment_id* appears in ``sequence``."""
        if not self.sequence:
            return ()
        return tuple(idx for idx, sid in enumerate(self.sequence, start=1) if sid == segment_id)

    @property
    def mode(self) -> str:
        """Return ``'off'``, ``'tm'`` (single range), or ``'ta'`` (2+ ranges)."""
        if not self.is_trim_mode:
            return "off"
        return "ta" if len(self.segments) >= 2 else "tm"

    @property
    def primary_segment(self) -> TrimSegment | None:
        return self.segments[0] if self.segments else None

    @property
    def active_segment(self) -> TrimSegment | None:
        if not self.segments:
            return None
        if self.active_segment_id is not None:
            for seg in self.segments:
                if seg.id == self.active_segment_id:
                    return seg
        return self.segments[0]

    def ordered_segments(self) -> tuple[TrimSegment, ...]:
        """Return segments in playback/render ``sequence`` order."""
        if not self.segments:
            return ()
        by_id = {seg.id: seg for seg in self.segments}
        ordered = [by_id[sid] for sid in self.sequence if sid in by_id]
        if ordered:
            return tuple(ordered)
        return self.segments

    @property
    def total_duration_ms(self) -> int:
        return sum(seg.duration_ms for seg in self.ordered_segments())

    @property
    def legacy_bounds_ms(self) -> tuple[int, int]:
        """Backward-compatible ``(start_ms, end_ms)`` from the primary segment."""
        if not self.is_trim_mode or not self.segments:
            return (0, 0)
        first = self.segments[0]
        return (first.start_ms, first.end_ms)

    def range_tuples_ms(self) -> list[tuple[int, int]]:
        """Ordered ``[(start_ms, end_ms), ...]`` ready for export/preview."""
        if not self.is_trim_mode:
            return []
        return [(seg.start_ms, seg.end_ms) for seg in self.ordered_segments()]

    def range_tuples_sec(self) -> list[tuple[float, float]]:
        """Ordered ``[(start_sec, end_sec), ...]`` ready for FFmpeg/MPV."""
        return [(s / 1000.0, e / 1000.0) for s, e in self.range_tuples_ms()]

    def to_dict(self) -> dict[str, Any]:
        """Serialize with both legacy single-trim and Multi-Trim keys."""
        start_ms, end_ms = self.legacy_bounds_ms
        return {
            "is_trim_mode": self.is_trim_mode,
            "trim_start_ms": start_ms,
            "trim_end_ms": end_ms,
            "trim_ranges": [seg.to_dict() for seg in self.segments] if self.is_trim_mode else [],
            "trim_sequence": list(self.sequence) if self.is_trim_mode else [],
            "trim_export_mode": (
                normalize_export_mode(self.export_mode) if self.is_trim_mode else EXPORT_MODE_JOINED
            ),
            "active_segment_id": self.active_segment_id if self.is_trim_mode else None,
        }


@dataclass(frozen=True)
class TrimChangeEvent:
    """Describes which aspects of ``TrimModel`` changed on a mutation."""

    state_changed: bool = False
    segments_changed: bool = False
    active_changed: bool = False
    mode_changed: bool = False
    history_changed: bool = False
    source: str = ""


TrimListener = Callable[[TrimSnapshot, TrimChangeEvent], None]


def _pick_next_color(existing_segments: Sequence[TrimSegment]) -> str:
    """Choose ``PRIMARY_SEGMENT_COLOR`` for #1 and the least-used palette hue for #2+."""
    if not existing_segments:
        return PRIMARY_SEGMENT_COLOR
    counts = {color: 0 for color in SEGMENT_COLOR_PALETTE}
    for seg in existing_segments:
        if seg.color in counts:
            counts[seg.color] += 1
    min_count = min(counts.values())
    for color in SEGMENT_COLOR_PALETTE:
        if counts[color] == min_count:
            return color
    return SEGMENT_COLOR_PALETTE[0]


def _sequence_matches_timeline(
    segments: Sequence[TrimSegment],
    sequence: Sequence[str],
) -> bool:
    return tuple(sequence) == tuple(seg.id for seg in segments)


def _normalize_snapshot(
    *,
    enabled: bool,
    segments: Sequence[TrimSegment],
    active_segment_id: str | None,
    sequence: Sequence[str] | None,
    duration_ms: int,
    export_mode: str = EXPORT_MODE_JOINED,
) -> TrimSnapshot:
    """Sanitize segments, enforce deterministic order & non-overlap, prune stale IDs."""
    if not enabled or not segments:
        return TrimSnapshot(enabled=False, segments=(), active_segment_id=None, sequence=())

    cleaned: list[TrimSegment] = []
    seen_ids: set[str] = set()
    for seg in segments:
        start = max(0, int(seg.start_ms))
        end = int(seg.end_ms)
        if duration_ms > 0:
            if start >= duration_ms:
                continue
            end = min(end, duration_ms)
        if end <= start:
            continue
        seg_id = seg.id.strip() if seg.id else _new_segment_id()
        while seg_id in seen_ids:
            seg_id = _new_segment_id()
        seen_ids.add(seg_id)
        cleaned.append(
            TrimSegment(
                id=seg_id,
                start_ms=start,
                end_ms=end,
                color=_sanitize_color(seg.color),
                label=seg.label,
            )
        )

    if not cleaned:
        return TrimSnapshot(enabled=False, segments=(), active_segment_id=None, sequence=())

    # Deterministic timeline order.
    cleaned.sort(key=lambda s: (s.start_ms, s.end_ms, s.id))

    # Enforce strict non-overlap (end_i <= start_{i+1}) by trimming/dropping collisions.
    non_overlapping: list[TrimSegment] = []
    for seg in cleaned:
        if not non_overlapping:
            non_overlapping.append(seg)
            continue
        prev = non_overlapping[-1]
        if seg.start_ms < prev.end_ms:
            shifted_start = prev.end_ms
            if seg.end_ms <= shifted_start:
                continue
            seg = TrimSegment(
                id=seg.id,
                start_ms=shifted_start,
                end_ms=seg.end_ms,
                color=seg.color,
                label=seg.label,
            )
        non_overlapping.append(seg)

    if not non_overlapping:
        return TrimSnapshot(enabled=False, segments=(), active_segment_id=None, sequence=())

    final_segments = tuple(non_overlapping)
    valid_ids = {seg.id for seg in final_segments}

    # Resolve active segment ID safely.
    final_active = active_segment_id if active_segment_id in valid_ids else final_segments[0].id

    # Prune stale IDs from sequence; default to timeline order if empty.
    raw_seq = tuple(sid for sid in (sequence or ()) if sid in valid_ids)
    if not raw_seq:
        final_seq = tuple(seg.id for seg in final_segments)
    else:
        final_seq = raw_seq

    return TrimSnapshot(
        enabled=True,
        segments=final_segments,
        active_segment_id=final_active,
        sequence=final_seq,
        export_mode=normalize_export_mode(export_mode),
    )


def snapshot_from_dict(
    data: Mapping[str, Any] | None,
    *,
    duration_ms: int = 0,
) -> TrimSnapshot:
    """Build a validated ``TrimSnapshot`` from legacy or Multi-Trim serialized data."""
    if not isinstance(data, Mapping):
        return TrimSnapshot()

    enabled = bool(data.get("is_trim_mode", data.get("enabled", False)))
    raw_ranges = data.get("trim_ranges")
    if raw_ranges is None:
        raw_ranges = data.get("segments")

    segments: list[TrimSegment] = []
    if isinstance(raw_ranges, Sequence) and not isinstance(raw_ranges, (str, bytes)):
        for entry in raw_ranges:
            fallback_color = _pick_next_color(segments)
            seg = TrimSegment.from_dict(entry, fallback_color=fallback_color)
            if seg is not None:
                segments.append(seg)

    if not segments and enabled:
        # Backward compatibility: synthesize a single TM segment from legacy scalars.
        start_ms = _parse_finite_ms(data.get("trim_start_ms"))
        end_ms = _parse_finite_ms(data.get("trim_end_ms"))
        if start_ms is not None and end_ms is not None:
            start_ms = max(0, start_ms)
            if end_ms > start_ms:
                segments.append(
                    TrimSegment(
                        id=_new_segment_id(),
                        start_ms=start_ms,
                        end_ms=end_ms,
                        color=PRIMARY_SEGMENT_COLOR,
                    )
                )

    raw_seq = data.get("trim_sequence")
    if raw_seq is None:
        raw_seq = data.get("sequence")
    sequence = (
        [str(sid) for sid in raw_seq if isinstance(sid, str) and sid.strip()]
        if isinstance(raw_seq, Sequence) and not isinstance(raw_seq, (str, bytes))
        else []
    )

    raw_active = data.get("active_segment_id")
    active_id = (
        str(raw_active).strip()
        if isinstance(raw_active, str) and raw_active.strip()
        else None
    )

    dur = _parse_finite_ms(duration_ms) or 0
    raw_mode = data.get("trim_export_mode", data.get("export_mode", EXPORT_MODE_JOINED))
    return _normalize_snapshot(
        enabled=enabled and bool(segments),
        segments=segments,
        active_segment_id=active_id,
        sequence=sequence,
        duration_ms=max(0, dur),
        export_mode=normalize_export_mode(raw_mode),
    )


def trim_fields_from_snapshot(snapshot: TrimSnapshot) -> dict[str, Any]:
    """Return the settings/session dict fields corresponding to *snapshot*."""
    start_ms, end_ms = snapshot.legacy_bounds_ms
    ranges_out = [seg.to_dict() for seg in snapshot.segments] if snapshot.is_trim_mode else []
    return {
        "is_trim_mode": snapshot.is_trim_mode,
        "trim_start_ms": start_ms,
        "trim_end_ms": end_ms,
        "trim_ranges": ranges_out,
        "trim_sequence": list(snapshot.sequence) if snapshot.is_trim_mode else [],
        "trim_export_mode": (
            normalize_export_mode(snapshot.export_mode)
            if snapshot.is_trim_mode
            else EXPORT_MODE_JOINED
        ),
    }


def snapshot_from_settings(settings: Any, *, duration_ms: int = 0) -> TrimSnapshot:
    """Extract a ``TrimSnapshot`` from a ``RenderJobSettings`` object or mapping."""
    if settings is None:
        return TrimSnapshot()
    if isinstance(settings, Mapping):
        return snapshot_from_dict(settings, duration_ms=duration_ms)
    return snapshot_from_dict(
        {
            "is_trim_mode": bool(getattr(settings, "is_trim_mode", False)),
            "trim_start_ms": getattr(settings, "trim_start_ms", 0),
            "trim_end_ms": getattr(settings, "trim_end_ms", 0),
            "trim_ranges": getattr(settings, "trim_ranges", None) or [],
            "trim_sequence": getattr(settings, "trim_sequence", None) or [],
            "trim_export_mode": getattr(settings, "trim_export_mode", EXPORT_MODE_JOINED),
        },
        duration_ms=duration_ms,
    )


def apply_snapshot_to_settings(settings: Any, snapshot: TrimSnapshot) -> None:
    """Write *snapshot* onto a ``RenderJobSettings`` instance keeping legacy scalars in sync."""
    fields = trim_fields_from_snapshot(snapshot)
    settings.is_trim_mode = fields["is_trim_mode"]
    settings.trim_start_ms = fields["trim_start_ms"]
    settings.trim_end_ms = fields["trim_end_ms"]
    if hasattr(settings, "trim_ranges"):
        settings.trim_ranges = fields["trim_ranges"]
    if hasattr(settings, "trim_sequence"):
        settings.trim_sequence = fields["trim_sequence"]
    if hasattr(settings, "trim_export_mode"):
        settings.trim_export_mode = fields["trim_export_mode"]


class TrimModel:
    """Stateful Multi-Trim manager with validation, non-overlap clamping, and undo/redo."""

    def __init__(
        self,
        duration_ms: int = 0,
        *,
        min_segment_ms: int = DEFAULT_MIN_SEGMENT_MS,
        max_history: int = DEFAULT_MAX_HISTORY,
    ) -> None:
        parsed_dur = _parse_finite_ms(duration_ms)
        self._duration_ms: int = max(0, parsed_dur or 0)
        parsed_min = _parse_finite_ms(min_segment_ms)
        self._min_segment_ms: int = max(1, parsed_min or DEFAULT_MIN_SEGMENT_MS)
        self._max_history: int = max(1, int(max_history))

        self._snapshot: TrimSnapshot = TrimSnapshot()
        self._undo_stack: list[TrimSnapshot] = []
        self._redo_stack: list[TrimSnapshot] = []
        self._edit_depth: int = 0
        self._edit_start_snapshot: TrimSnapshot | None = None
        self._listeners: list[TrimListener] = []

    # -- Properties -----------------------------------------------------------

    @property
    def duration_ms(self) -> int:
        return self._duration_ms

    @property
    def min_segment_ms(self) -> int:
        return self._min_segment_ms

    @property
    def effective_min_segment_ms(self) -> int:
        """Minimum length capped for clips shorter than ``min_segment_ms``."""
        if self._duration_ms > 0:
            return max(1, min(self._min_segment_ms, self._duration_ms))
        return self._min_segment_ms

    @property
    def snapshot(self) -> TrimSnapshot:
        return self._snapshot

    @property
    def enabled(self) -> bool:
        return self._snapshot.is_trim_mode

    @property
    def is_trim_mode(self) -> bool:
        return self._snapshot.is_trim_mode

    @property
    def is_multi_trim(self) -> bool:
        return self._snapshot.is_multi_trim

    @property
    def mode(self) -> str:
        return self._snapshot.mode

    @property
    def segments(self) -> tuple[TrimSegment, ...]:
        return self._snapshot.segments

    @property
    def active_segment_id(self) -> str | None:
        return self._snapshot.active_segment_id

    @property
    def active_segment(self) -> TrimSegment | None:
        return self._snapshot.active_segment

    @property
    def sequence(self) -> tuple[str, ...]:
        return self._snapshot.sequence

    @property
    def export_mode(self) -> str:
        return self._snapshot.export_mode

    @property
    def has_custom_sequence(self) -> bool:
        return self._snapshot.has_custom_sequence

    @property
    def has_multi_step_sequence(self) -> bool:
        return self._snapshot.has_multi_step_sequence

    @property
    def total_duration_ms(self) -> int:
        return self._snapshot.total_duration_ms

    @property
    def active_start_ms(self) -> int:
        seg = self._snapshot.active_segment
        return seg.start_ms if seg is not None else 0

    @property
    def active_end_ms(self) -> int:
        seg = self._snapshot.active_segment
        return seg.end_ms if seg is not None else 0

    @property
    def primary_start_ms(self) -> int:
        return self._snapshot.legacy_bounds_ms[0]

    @property
    def primary_end_ms(self) -> int:
        return self._snapshot.legacy_bounds_ms[1]

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    @property
    def in_edit_transaction(self) -> bool:
        return self._edit_depth > 0

    # -- Listeners ------------------------------------------------------------

    def add_listener(self, listener: TrimListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: TrimListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self, event: TrimChangeEvent) -> None:
        if not (
            event.state_changed
            or event.segments_changed
            or event.active_changed
            or event.mode_changed
            or event.history_changed
        ):
            return
        snap = self._snapshot
        for listener in list(self._listeners):
            listener(snap, event)

    # -- Queries & Validation -------------------------------------------------

    def get_segment(self, segment_id: str | None) -> TrimSegment | None:
        if not segment_id:
            return None
        for seg in self._snapshot.segments:
            if seg.id == segment_id:
                return seg
        return None

    def index_of(self, segment_id: str | None) -> int:
        if not segment_id:
            return -1
        for idx, seg in enumerate(self._snapshot.segments):
            if seg.id == segment_id:
                return idx
        return -1

    def ordered_segments(self) -> tuple[TrimSegment, ...]:
        return self._snapshot.ordered_segments()

    def segment_at(self, ms: float) -> TrimSegment | None:
        """Return the segment covering *ms*, preferring the active segment on shared seams."""
        parsed = _parse_finite_ms(ms)
        if parsed is None or not self._snapshot.segments:
            return None
        matches = [seg for seg in self._snapshot.segments if seg.start_ms <= parsed <= seg.end_ms]
        if not matches:
            return None
        for seg in matches:
            if seg.id == self._snapshot.active_segment_id:
                return seg
        return matches[0]

    def free_gap_at(self, ms: float) -> tuple[int, int] | None:
        """Return ``(gap_start_ms, gap_end_ms)`` if *ms* lies outside all segments."""
        if self._duration_ms <= 0:
            return None
        parsed = _parse_finite_ms(ms)
        if parsed is None:
            return None
        clamped = max(0, min(parsed, self._duration_ms))
        if not self._snapshot.segments:
            return (0, self._duration_ms)

        prev_end = 0
        for seg in self._snapshot.segments:
            if seg.start_ms <= clamped <= seg.end_ms:
                return None
            if clamped < seg.start_ms:
                return (prev_end, seg.start_ms) if seg.start_ms > prev_end else None
            prev_end = seg.end_ms

        return (prev_end, self._duration_ms) if self._duration_ms > prev_end else None

    def _free_gap_for_start(self, start_ms: int) -> tuple[int, int] | None:
        """Return ``(gap_start, gap_end)`` where a new segment may start at *start_ms*.

        Unlike ``free_gap_at``, allows starting exactly on a preceding segment's
        ``end_ms`` (touching boundary ``end_i == start_{i+1}``) when space exists
        to the right.
        """
        if self._duration_ms <= 0:
            return None
        clamped = max(0, min(start_ms, self._duration_ms))
        if not self._snapshot.segments:
            return (0, self._duration_ms)

        prev_end = 0
        for seg in self._snapshot.segments:
            if seg.start_ms <= clamped < seg.end_ms:
                return None
            if clamped < seg.start_ms:
                return (prev_end, seg.start_ms) if seg.start_ms > prev_end else None
            prev_end = seg.end_ms

        return (prev_end, self._duration_ms) if self._duration_ms > prev_end else None

    def can_add_segment_at(self, ms: float) -> bool:
        """True when there is enough free space around *ms* for a new segment."""
        if self._duration_ms <= 0:
            return False
        gap = self.free_gap_at(ms)
        if gap is None:
            return False
        return (gap[1] - gap[0]) >= self.effective_min_segment_ms

    def can_split_at(
        self,
        ms: float,
        segment_id: str | None = None,
        *,
        gap_ms: int = 0,
    ) -> bool:
        """True when *ms* can split the target segment into two valid halves."""
        split_pt = _parse_finite_ms(ms)
        if split_pt is None:
            return False
        target = (
            self.get_segment(segment_id)
            if segment_id is not None
            else self.segment_at(split_pt)
        )
        if target is None:
            return False
        gap = max(0, _parse_finite_ms(gap_ms) or 0)
        left_end = split_pt - (gap // 2)
        right_start = left_end + gap
        min_len = self.effective_min_segment_ms
        return (
            left_end - target.start_ms >= min_len
            and target.end_ms - right_start >= min_len
        )

    def next_segment_color(self) -> str:
        """Return the color that would be assigned to the next added segment."""
        return _pick_next_color(self._snapshot.segments)

    def free_gaps(self) -> tuple[tuple[int, int], ...]:
        """Return all free intervals ``(start_ms, end_ms)`` >= ``effective_min_segment_ms``."""
        if self._duration_ms <= 0:
            return ()
        min_len = self.effective_min_segment_ms
        if not self._snapshot.segments:
            return ((0, self._duration_ms),) if self._duration_ms >= min_len else ()

        gaps: list[tuple[int, int]] = []
        prev_end = 0
        for seg in self._snapshot.segments:
            if seg.start_ms - prev_end >= min_len:
                gaps.append((prev_end, seg.start_ms))
            prev_end = max(prev_end, seg.end_ms)
        if self._duration_ms - prev_end >= min_len:
            gaps.append((prev_end, self._duration_ms))
        return tuple(gaps)

    def find_free_slot(
        self,
        anchor_ms: float | None = None,
        *,
        preferred_length_ms: int = DEFAULT_SEGMENT_LENGTH_MS,
    ) -> tuple[int, int] | None:
        """Pick an available ``(start_ms, end_ms)`` range near *anchor_ms* (or first gap)."""
        gaps = self.free_gaps()
        if not gaps:
            return None
        req_len = max(
            self.effective_min_segment_ms,
            _parse_finite_ms(preferred_length_ms) or DEFAULT_SEGMENT_LENGTH_MS,
        )
        anchor = _parse_finite_ms(anchor_ms) if anchor_ms is not None else None
        if anchor is None:
            gs, ge = gaps[0]
            span = min(req_len, ge - gs)
            return (gs, gs + span)

        clamped = max(0, min(anchor, self._duration_ms))
        for gs, ge in gaps:
            if gs <= clamped <= ge:
                span = min(req_len, ge - gs)
                start = clamped - (span // 2)
                end = start + span
                if start < gs:
                    start = gs
                    end = gs + span
                if end > ge:
                    end = ge
                    start = ge - span
                return (start, end)

        best_gs, best_ge = min(
            gaps,
            key=lambda g: min(abs(clamped - g[0]), abs(clamped - g[1])),
        )
        span = min(req_len, best_ge - best_gs)
        if clamped < best_gs:
            return (best_gs, best_gs + span)
        return (best_ge - span, best_ge)

    def neighbor_bounds(self, segment_id: str) -> tuple[int, int] | None:
        """Return ``(min_start_ms, max_end_ms)`` allowed without overlapping neighbors."""
        idx = self.index_of(segment_id)
        if idx < 0:
            return None
        segs = self._snapshot.segments
        left_limit = segs[idx - 1].end_ms if idx > 0 else 0
        if idx + 1 < len(segs):
            right_limit = segs[idx + 1].start_ms
        elif self._duration_ms > 0:
            right_limit = self._duration_ms
        else:
            right_limit = segs[idx].end_ms
        return (left_limit, right_limit)

    def validate_new_range(self, start_ms: float, end_ms: float) -> tuple[bool, str]:
        """Explicitly validate whether ``[start_ms, end_ms]`` can be added without overlap."""
        if self._duration_ms <= 0:
            return (False, "Clip duration is not set")
        start = _parse_finite_ms(start_ms)
        end = _parse_finite_ms(end_ms)
        if start is None or end is None:
            return (False, "Timestamps must be finite numbers")
        if start < 0 or end > self._duration_ms:
            return (False, "Range exceeds clip bounds")
        if end <= start:
            return (False, "End must be greater than start")
        if end - start < self.effective_min_segment_ms:
            return (False, f"Range shorter than minimum {self.effective_min_segment_ms} ms")
        for seg in self._snapshot.segments:
            if start < seg.end_ms and end > seg.start_ms:
                return (False, "Range overlaps an existing trim segment")
        return (True, "")

    # -- Internal state transitions & Undo/Redo -------------------------------

    def _apply_new_snapshot(
        self,
        new_snapshot: TrimSnapshot,
        *,
        record_undo: bool,
        source: str,
        allow_noop_history: bool = False,
    ) -> bool:
        old = self._snapshot
        if new_snapshot == old and not allow_noop_history:
            return False

        old_can_undo = self.can_undo
        old_can_redo = self.can_redo

        if record_undo and self._edit_depth == 0 and new_snapshot != old:
            self._push_undo(old)
            self._redo_stack.clear()

        self._snapshot = new_snapshot
        history_changed = (self.can_undo != old_can_undo) or (self.can_redo != old_can_redo)
        event = TrimChangeEvent(
            state_changed=(new_snapshot != old),
            segments_changed=(
                new_snapshot.segments != old.segments
                or new_snapshot.sequence != old.sequence
                or new_snapshot.export_mode != old.export_mode
                or new_snapshot.enabled != old.enabled
            ),
            active_changed=(new_snapshot.active_segment_id != old.active_segment_id),
            mode_changed=(new_snapshot.is_trim_mode != old.is_trim_mode),
            history_changed=history_changed,
            source=source,
        )
        self._notify(event)
        return True

    def _push_undo(self, snapshot: TrimSnapshot) -> None:
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > self._max_history:
            overflow = len(self._undo_stack) - self._max_history
            del self._undo_stack[:overflow]

    def begin_edit(self) -> None:
        """Start a batched edit transaction (e.g., dragging a trim handle)."""
        if self._edit_depth == 0:
            self._edit_start_snapshot = self._snapshot
        self._edit_depth += 1

    def commit_edit(self, *, source: str = "commit_edit") -> bool:
        """End a batched transaction, pushing at most one undo step if state changed."""
        if self._edit_depth <= 0:
            return False
        self._edit_depth -= 1
        if self._edit_depth > 0:
            return False

        baseline = self._edit_start_snapshot
        self._edit_start_snapshot = None
        if baseline is None or baseline == self._snapshot:
            return False

        old_can_undo = self.can_undo
        old_can_redo = self.can_redo
        self._push_undo(baseline)
        self._redo_stack.clear()
        history_changed = (self.can_undo != old_can_undo) or (self.can_redo != old_can_redo)
        if history_changed:
            self._notify(TrimChangeEvent(history_changed=True, source=source))
        return True

    def cancel_edit(self, *, source: str = "cancel_edit") -> bool:
        """Abort an active transaction and restore the pre-edit snapshot."""
        if self._edit_depth <= 0:
            return False
        self._edit_depth = 0
        baseline = self._edit_start_snapshot
        self._edit_start_snapshot = None
        if baseline is None:
            return False
        return self._apply_new_snapshot(baseline, record_undo=False, source=source)

    def undo(self) -> bool:
        """Revert to the previous trim snapshot, sanitized against current duration."""
        if self._edit_depth > 0:
            self.commit_edit(source="undo_flush")
        if not self._undo_stack:
            return False

        old = self._snapshot
        old_can_undo = self.can_undo
        old_can_redo = self.can_redo

        target = self._undo_stack.pop()
        sanitized = _normalize_snapshot(
            enabled=target.enabled,
            segments=target.segments,
            active_segment_id=target.active_segment_id,
            sequence=target.sequence,
            duration_ms=self._duration_ms,
            export_mode=target.export_mode,
        )
        self._redo_stack.append(old)
        if len(self._redo_stack) > self._max_history:
            del self._redo_stack[: len(self._redo_stack) - self._max_history]

        self._snapshot = sanitized
        self._notify(
            TrimChangeEvent(
                state_changed=(sanitized != old),
                segments_changed=(
                    sanitized.segments != old.segments
                    or sanitized.sequence != old.sequence
                    or sanitized.export_mode != old.export_mode
                    or sanitized.enabled != old.enabled
                ),
                active_changed=(sanitized.active_segment_id != old.active_segment_id),
                mode_changed=(sanitized.is_trim_mode != old.is_trim_mode),
                history_changed=(
                    self.can_undo != old_can_undo or self.can_redo != old_can_redo
                ),
                source="undo",
            )
        )
        return True

    def redo(self) -> bool:
        """Re-apply the last undone snapshot, sanitized against current duration."""
        if self._edit_depth > 0:
            self.commit_edit(source="redo_flush")
        if not self._redo_stack:
            return False

        old = self._snapshot
        old_can_undo = self.can_undo
        old_can_redo = self.can_redo

        target = self._redo_stack.pop()
        sanitized = _normalize_snapshot(
            enabled=target.enabled,
            segments=target.segments,
            active_segment_id=target.active_segment_id,
            sequence=target.sequence,
            duration_ms=self._duration_ms,
            export_mode=target.export_mode,
        )
        self._push_undo(old)

        self._snapshot = sanitized
        self._notify(
            TrimChangeEvent(
                state_changed=(sanitized != old),
                segments_changed=(
                    sanitized.segments != old.segments
                    or sanitized.sequence != old.sequence
                    or sanitized.export_mode != old.export_mode
                    or sanitized.enabled != old.enabled
                ),
                active_changed=(sanitized.active_segment_id != old.active_segment_id),
                mode_changed=(sanitized.is_trim_mode != old.is_trim_mode),
                history_changed=(
                    self.can_undo != old_can_undo or self.can_redo != old_can_redo
                ),
                source="redo",
            )
        )
        return True

    def clear_history(self) -> None:
        """Drop all undo/redo entries without altering the active trim state."""
        had_history = self.can_undo or self.can_redo
        self._undo_stack.clear()
        self._redo_stack.clear()
        if had_history:
            self._notify(TrimChangeEvent(history_changed=True, source="clear_history"))

    # -- Mutations ------------------------------------------------------------

    def set_duration(self, duration_ms: float) -> bool:
        """Update clip duration and clamp/prune segments if a positive duration shrinks."""
        parsed = _parse_finite_ms(duration_ms)
        new_dur = max(0, parsed or 0)
        if new_dur == self._duration_ms:
            return False
        self._duration_ms = new_dur
        if new_dur <= 0 or not self._snapshot.segments:
            return True

        normalized = _normalize_snapshot(
            enabled=self._snapshot.enabled,
            segments=self._snapshot.segments,
            active_segment_id=self._snapshot.active_segment_id,
            sequence=self._snapshot.sequence,
            duration_ms=new_dur,
            export_mode=self._snapshot.export_mode,
        )
        self._apply_new_snapshot(normalized, record_undo=False, source="set_duration")
        return True

    def enable_default(
        self,
        anchor_ms: float = 0.0,
        *,
        length_ms: int = DEFAULT_SEGMENT_LENGTH_MS,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Enable TM with a default segment anchored at *anchor_ms* (10s capped to duration)."""
        if self._duration_ms <= 0:
            return None
        anchor = _parse_finite_ms(anchor_ms)
        start = max(0, min(anchor if anchor is not None else 0, self._duration_ms))
        req_len = max(
            self.effective_min_segment_ms,
            _parse_finite_ms(length_ms) or DEFAULT_SEGMENT_LENGTH_MS,
        )
        end = min(start + req_len, self._duration_ms)
        min_len = self.effective_min_segment_ms
        if end - start < min_len:
            start = max(0, self._duration_ms - min_len)
            end = self._duration_ms
        if end <= start:
            return None

        seg = TrimSegment(
            id=_new_segment_id(),
            start_ms=start,
            end_ms=end,
            color=PRIMARY_SEGMENT_COLOR,
        )
        new_snap = TrimSnapshot(
            enabled=True,
            segments=(seg,),
            active_segment_id=seg.id,
            sequence=(seg.id,),
        )
        self._apply_new_snapshot(new_snap, record_undo=record_undo, source="enable_default")
        return seg

    def disable(self, *, record_undo: bool = True) -> bool:
        """Exit Trim Mode and clear all segments."""
        if not self._snapshot.is_trim_mode and not self._snapshot.segments:
            return False
        return self._apply_new_snapshot(
            TrimSnapshot(),
            record_undo=record_undo,
            source="disable",
        )

    def set_single_range(
        self,
        start_ms: float,
        end_ms: float,
        *,
        color: str | None = None,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Replace state with one validated TM segment (backward-compatible API)."""
        start = _parse_finite_ms(start_ms)
        end = _parse_finite_ms(end_ms)
        if start is None or end is None:
            return None
        start = max(0, start)
        if self._duration_ms > 0:
            min_len = self.effective_min_segment_ms
            if end <= start:
                return None
            start = min(start, max(0, self._duration_ms - min_len))
            end = max(start + min_len, min(end, self._duration_ms))
            if end > self._duration_ms:
                end = self._duration_ms
        if end <= start:
            return None

        existing_single = self._snapshot.segments[0] if len(self._snapshot.segments) == 1 else None
        seg_id = existing_single.id if existing_single is not None else _new_segment_id()
        seg_color = (
            _sanitize_color(color, fallback=PRIMARY_SEGMENT_COLOR)
            if color is not None
            else (existing_single.color if existing_single is not None else PRIMARY_SEGMENT_COLOR)
        )
        seg_label = existing_single.label if existing_single is not None else ""
        seg = TrimSegment(
            id=seg_id,
            start_ms=start,
            end_ms=end,
            color=seg_color,
            label=seg_label,
        )
        new_snap = TrimSnapshot(
            enabled=True,
            segments=(seg,),
            active_segment_id=seg.id,
            sequence=(seg.id,),
        )
        self._apply_new_snapshot(new_snap, record_undo=record_undo, source="set_single_range")
        return seg

    def add_segment(
        self,
        start_ms: float,
        end_ms: float | None = None,
        *,
        preferred_length_ms: int = DEFAULT_SEGMENT_LENGTH_MS,
        color: str | None = None,
        label: str = "",
        activate: bool = True,
        clamp: bool = True,
        centered: bool = False,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Add a new non-overlapping segment, clamping into the free gap when *clamp* is True."""
        if self._duration_ms <= 0:
            return None
        parsed_start = _parse_finite_ms(start_ms)
        if parsed_start is None:
            return None
        min_len = self.effective_min_segment_ms

        if end_ms is None:
            gap = self.free_gap_at(parsed_start)
            if gap is None:
                return None
            gap_start, gap_end = gap
            if gap_end - gap_start < min_len:
                return None
            req_len = max(
                min_len,
                _parse_finite_ms(preferred_length_ms) or DEFAULT_SEGMENT_LENGTH_MS,
            )
            if centered:
                span = min(req_len, gap_end - gap_start)
                start = parsed_start - (span // 2)
                end = start + span
                if start < gap_start:
                    start = gap_start
                    end = gap_start + span
                if end > gap_end:
                    end = gap_end
                    start = gap_end - span
            else:
                start = max(gap_start, min(parsed_start, gap_end))
                end = min(start + req_len, gap_end)
                if end - start < min_len:
                    start = max(gap_start, gap_end - min_len)
                    end = gap_end
        else:
            parsed_end = _parse_finite_ms(end_ms)
            if parsed_end is None:
                return None
            if not clamp:
                ok, _ = self.validate_new_range(parsed_start, parsed_end)
                if not ok:
                    return None
                start, end = parsed_start, parsed_end
            else:
                if parsed_end <= parsed_start:
                    return None
                gap = self._free_gap_for_start(parsed_start)
                if gap is None:
                    return None
                gap_start, gap_end = gap
                if gap_end - gap_start < min_len:
                    return None
                start = max(gap_start, min(parsed_start, gap_end - min_len))
                end = max(start + min_len, min(parsed_end, gap_end))

        if end - start < min_len or end > self._duration_ms or start < 0:
            return None

        seg_color = (
            _sanitize_color(color, fallback=_pick_next_color(self._snapshot.segments))
            if color is not None
            else _pick_next_color(self._snapshot.segments)
        )
        new_seg = TrimSegment(
            id=_new_segment_id(),
            start_ms=start,
            end_ms=end,
            color=seg_color,
            label=str(label).strip() if isinstance(label, str) else "",
        )

        old_segs = self._snapshot.segments
        new_segs = tuple(sorted((*old_segs, new_seg), key=lambda s: (s.start_ms, s.end_ms, s.id)))

        if (
            _sequence_matches_timeline(old_segs, self._snapshot.sequence)
            or not self._snapshot.sequence
        ):
            new_seq = tuple(s.id for s in new_segs)
        else:
            new_seq = (*self._snapshot.sequence, new_seg.id)

        if activate or not self._snapshot.active_segment_id:
            new_active = new_seg.id
        else:
            new_active = self._snapshot.active_segment_id
        new_snap = TrimSnapshot(
            enabled=True,
            segments=new_segs,
            active_segment_id=new_active,
            sequence=new_seq,
            export_mode=self._snapshot.export_mode,
        )
        self._apply_new_snapshot(new_snap, record_undo=record_undo, source="add_segment")
        return new_seg

    def remove_segment(self, segment_id: str, *, record_undo: bool = True) -> bool:
        """Delete a segment by ID, updating active fallback and disabling Trim if none remain."""
        idx = self.index_of(segment_id)
        if idx < 0:
            return False

        old_segs = self._snapshot.segments
        remaining = tuple(seg for seg in old_segs if seg.id != segment_id)
        if not remaining:
            return self._apply_new_snapshot(
                TrimSnapshot(),
                record_undo=record_undo,
                source="remove_segment",
            )

        # Active fallback: keep existing active if it survived; otherwise pick nearest neighbor.
        if self._snapshot.active_segment_id == segment_id:
            fallback_idx = min(idx, len(remaining) - 1)
            new_active = remaining[fallback_idx].id
        else:
            new_active = self._snapshot.active_segment_id

        new_seq = tuple(sid for sid in self._snapshot.sequence if sid != segment_id)
        if not new_seq:
            new_seq = tuple(seg.id for seg in remaining)

        new_snap = TrimSnapshot(
            enabled=True,
            segments=remaining,
            active_segment_id=new_active,
            sequence=new_seq,
            export_mode=self._snapshot.export_mode,
        )
        return self._apply_new_snapshot(new_snap, record_undo=record_undo, source="remove_segment")

    def split_segment(
        self,
        segment_id: str | None,
        split_ms: float,
        *,
        gap_ms: int = 0,
        activate_right: bool = True,
        record_undo: bool = True,
    ) -> tuple[TrimSegment, TrimSegment] | None:
        """Split a segment at *split_ms* into two valid non-overlapping segments.

        The left half preserves the original segment ``id`` and color; the right
        half receives a new persistent ``id`` and contrasting palette color.
        """
        split_pt = _parse_finite_ms(split_ms)
        if split_pt is None:
            return None

        target = (
            self.get_segment(segment_id)
            if segment_id is not None
            else self.segment_at(split_pt)
        )
        if target is None:
            return None

        gap = max(0, _parse_finite_ms(gap_ms) or 0)
        left_end = split_pt - (gap // 2)
        right_start = left_end + gap
        min_len = self.effective_min_segment_ms

        if left_end - target.start_ms < min_len or target.end_ms - right_start < min_len:
            return None

        left = TrimSegment(
            id=target.id,
            start_ms=target.start_ms,
            end_ms=left_end,
            color=target.color,
            label=target.label,
        )
        right = TrimSegment(
            id=_new_segment_id(),
            start_ms=right_start,
            end_ms=target.end_ms,
            color=_pick_next_color(self._snapshot.segments),
            label="",
        )

        others = [seg for seg in self._snapshot.segments if seg.id != target.id]
        new_segs = tuple(
            sorted([*others, left, right], key=lambda s: (s.start_ms, s.end_ms, s.id))
        )

        new_seq_list: list[str] = []
        for sid in self._snapshot.sequence:
            if sid == target.id:
                new_seq_list.extend((left.id, right.id))
            else:
                new_seq_list.append(sid)
        new_seq = tuple(new_seq_list) if new_seq_list else tuple(s.id for s in new_segs)

        new_active = right.id if activate_right else left.id
        new_snap = TrimSnapshot(
            enabled=True,
            segments=new_segs,
            active_segment_id=new_active,
            sequence=new_seq,
            export_mode=self._snapshot.export_mode,
        )
        self._apply_new_snapshot(new_snap, record_undo=record_undo, source="split_segment")
        return (left, right)

    def update_segment(
        self,
        segment_id: str,
        *,
        start_ms: float | None = None,
        end_ms: float | None = None,
        color: str | None = None,
        label: str | None = None,
        clamp: bool = True,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Edit bounds or metadata of an existing segment with strict non-overlap rules."""
        idx = self.index_of(segment_id)
        if idx < 0:
            return None

        current = self._snapshot.segments[idx]
        bounds = self.neighbor_bounds(segment_id)
        if bounds is None:
            return None
        left_limit, right_limit = bounds
        min_len = self.effective_min_segment_ms

        new_start = current.start_ms
        new_end = current.end_ms
        if start_ms is not None:
            parsed = _parse_finite_ms(start_ms)
            if parsed is None:
                return None
            new_start = parsed
        if end_ms is not None:
            parsed = _parse_finite_ms(end_ms)
            if parsed is None:
                return None
            new_end = parsed

        if not clamp:
            if new_start < left_limit or new_end > right_limit:
                return None
            if new_end - new_start < min_len:
                return None
        else:
            if right_limit - left_limit < min_len:
                return None
            if start_ms is not None and end_ms is None:
                max_start = max(left_limit, new_end - min_len)
                new_start = max(left_limit, min(new_start, max_start))
            elif end_ms is not None and start_ms is None:
                min_end = min(right_limit, new_start + min_len)
                new_end = min(right_limit, max(new_end, min_end))
            else:
                new_start = max(left_limit, min(new_start, right_limit - min_len))
                new_end = max(new_start + min_len, min(new_end, right_limit))

        if new_end <= new_start or new_start < left_limit or new_end > right_limit:
            return None

        new_color = (
            _sanitize_color(color, fallback=current.color)
            if color is not None
            else current.color
        )
        new_label = str(label).strip() if isinstance(label, str) else current.label

        updated = TrimSegment(
            id=current.id,
            start_ms=new_start,
            end_ms=new_end,
            color=new_color,
            label=new_label,
        )
        segs_list = list(self._snapshot.segments)
        segs_list[idx] = updated
        new_snap = TrimSnapshot(
            enabled=True,
            segments=tuple(segs_list),
            active_segment_id=self._snapshot.active_segment_id,
            sequence=self._snapshot.sequence,
            export_mode=self._snapshot.export_mode,
        )
        self._apply_new_snapshot(new_snap, record_undo=record_undo, source="update_segment")
        return updated

    def set_active_start_to(
        self,
        pos_ms: float,
        *,
        uno_reverse: bool = True,
        allow_teleport: bool = False,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Snap the active segment's start handle to *pos_ms* (✂1 behavior).

        When *uno_reverse* is True and *pos_ms* is past the active segment's
        current end, shifts the entire segment forward (preserving duration)
        within the available neighbor bounds ``[left_limit, right_limit]``.
        When *allow_teleport* is True and *pos_ms* lies outside neighbor bounds,
        moves the active segment into the free gap containing *pos_ms* without
        shrinking it against an obstacle.
        """
        active = self.active_segment
        if active is None:
            return None
        pos = _parse_finite_ms(pos_ms)
        if pos is None:
            return None
        bounds = self.neighbor_bounds(active.id)
        if bounds is None:
            return None
        left_limit, right_limit = bounds
        min_len = self.effective_min_segment_ms

        if allow_teleport and (pos < left_limit or pos > right_limit):
            others = [s for s in self._snapshot.segments if s.id != active.id]
            cursor = 0
            target_gap: tuple[int, int] | None = None
            for seg in others:
                if cursor < seg.start_ms and cursor <= pos <= seg.start_ms:
                    target_gap = (cursor, seg.start_ms)
                    break
                cursor = max(cursor, seg.end_ms)
            if (
                target_gap is None
                and cursor < self._duration_ms
                and cursor <= pos <= self._duration_ms
            ):
                target_gap = (cursor, self._duration_ms)
            if target_gap is None:
                return None
            g_start, g_end = target_gap
            if g_end - g_start < min_len:
                return None
            span = max(min_len, active.duration_ms)
            new_start = max(g_start, min(pos, g_end - min_len))
            new_end = min(new_start + span, g_end)
            if new_end - new_start < min_len:
                new_start = max(g_start, g_end - min_len)
                new_end = g_end
            moved = TrimSegment(
                id=active.id,
                start_ms=new_start,
                end_ms=new_end,
                color=active.color,
                label=active.label,
            )
            merged = sorted(
                [*others, moved],
                key=lambda s: (s.start_ms, s.end_ms, s.id),
            )
            new_snap = TrimSnapshot(
                enabled=self._snapshot.enabled,
                segments=tuple(merged),
                active_segment_id=active.id,
                sequence=self._snapshot.sequence,
                export_mode=self._snapshot.export_mode,
            )
            self._apply_new_snapshot(
                new_snap, record_undo=record_undo, source="set_active_start_to"
            )
            return self.get_segment(active.id)

        pos = max(left_limit, min(pos, right_limit))

        if uno_reverse and pos >= active.end_ms:
            span = max(min_len, active.duration_ms)
            new_start = min(pos, max(left_limit, right_limit - min_len))
            new_end = min(new_start + span, right_limit)
            return self.update_segment(
                active.id,
                start_ms=new_start,
                end_ms=new_end,
                clamp=True,
                record_undo=record_undo,
            )
        return self.update_segment(
            active.id,
            start_ms=pos,
            clamp=True,
            record_undo=record_undo,
        )

    def set_active_end_to(
        self,
        pos_ms: float,
        *,
        uno_reverse: bool = True,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        """Snap the active segment's end handle to *pos_ms* (✂2 behavior).

        When *uno_reverse* is True and *pos_ms* is before the active segment's
        current start, shifts the entire segment backward (preserving duration)
        within ``[left_limit, right_limit]``.
        """
        active = self.active_segment
        if active is None:
            return None
        pos = _parse_finite_ms(pos_ms)
        if pos is None:
            return None
        bounds = self.neighbor_bounds(active.id)
        if bounds is None:
            return None
        left_limit, right_limit = bounds
        min_len = self.effective_min_segment_ms
        pos = max(left_limit, min(pos, right_limit))

        if uno_reverse and pos <= active.start_ms:
            span = max(min_len, active.duration_ms)
            new_end = max(pos, min(right_limit, left_limit + min_len))
            new_start = max(new_end - span, left_limit)
            return self.update_segment(
                active.id,
                start_ms=new_start,
                end_ms=new_end,
                clamp=True,
                record_undo=record_undo,
            )
        return self.update_segment(
            active.id,
            end_ms=pos,
            clamp=True,
            record_undo=record_undo,
        )

    def set_active_segment(self, segment_id: str | None) -> bool:
        """Select the active segment independently of playhead position (no undo step)."""
        if not segment_id:
            return False
        if self.get_segment(segment_id) is None:
            return False
        if self._snapshot.active_segment_id == segment_id:
            return False
        new_snap = TrimSnapshot(
            enabled=self._snapshot.enabled,
            segments=self._snapshot.segments,
            active_segment_id=segment_id,
            sequence=self._snapshot.sequence,
            export_mode=self._snapshot.export_mode,
        )
        return self._apply_new_snapshot(new_snap, record_undo=False, source="set_active_segment")

    # -- Sequence Rendering (v63 PRO) -----------------------------------------

    def set_export_mode(self, mode: str, *, record_undo: bool = True) -> bool:
        """Switch Multi-Trim export between ``'joined'`` and ``'separate'`` clips."""
        if not self._snapshot.is_trim_mode:
            return False
        norm = normalize_export_mode(mode)
        if norm == self._snapshot.export_mode:
            return False
        new_snap = TrimSnapshot(
            enabled=True,
            segments=self._snapshot.segments,
            active_segment_id=self._snapshot.active_segment_id,
            sequence=self._snapshot.sequence,
            export_mode=norm,
        )
        return self._apply_new_snapshot(
            new_snap, record_undo=record_undo, source="set_export_mode"
        )

    def set_sequence(
        self,
        segment_ids: Sequence[str],
        *,
        record_undo: bool = True,
    ) -> bool:
        """Set an explicit playback/render sequence of existing segment IDs (repeats allowed)."""
        if not self._snapshot.is_trim_mode or not segment_ids:
            return False
        valid_ids = {seg.id for seg in self._snapshot.segments}
        cleaned = tuple(str(sid) for sid in segment_ids)
        if any(sid not in valid_ids for sid in cleaned):
            return False
        new_snap = TrimSnapshot(
            enabled=True,
            segments=self._snapshot.segments,
            active_segment_id=self._snapshot.active_segment_id,
            sequence=cleaned,
            export_mode=self._snapshot.export_mode,
        )
        return self._apply_new_snapshot(new_snap, record_undo=record_undo, source="set_sequence")

    def move_sequence_item(
        self, index: int, delta: int, *, record_undo: bool = True
    ) -> bool:
        """Move step *index* inside ``sequence`` by *delta* positions."""
        if not self._snapshot.is_trim_mode:
            return False
        seq = list(self._snapshot.sequence)
        target = index + delta
        if not (0 <= index < len(seq)) or not (0 <= target < len(seq)) or target == index:
            return False
        item = seq.pop(index)
        seq.insert(target, item)
        return self.set_sequence(seq, record_undo=record_undo)

    def duplicate_sequence_item(self, index: int, *, record_undo: bool = True) -> bool:
        """Insert a repeat of step *index* immediately after it in ``sequence``."""
        if not self._snapshot.is_trim_mode:
            return False
        seq = list(self._snapshot.sequence)
        if not (0 <= index < len(seq)):
            return False
        seq.insert(index + 1, seq[index])
        return self.set_sequence(seq, record_undo=record_undo)

    def remove_sequence_item(self, index: int, *, record_undo: bool = True) -> bool:
        """Remove step *index* from ``sequence`` (keeps at least 1 step)."""
        if not self._snapshot.is_trim_mode:
            return False
        seq = list(self._snapshot.sequence)
        if len(seq) <= 1 or not (0 <= index < len(seq)):
            return False
        seq.pop(index)
        return self.set_sequence(seq, record_undo=record_undo)

    def append_to_sequence(self, segment_id: str, *, record_undo: bool = True) -> bool:
        """Append an existing *segment_id* to the end of ``sequence``."""
        if not self._snapshot.is_trim_mode:
            return False
        valid_ids = {seg.id for seg in self._snapshot.segments}
        if segment_id not in valid_ids:
            return False
        seq = list(self._snapshot.sequence)
        seq.append(segment_id)
        return self.set_sequence(seq, record_undo=record_undo)

    def reset_sequence(self, *, record_undo: bool = True) -> bool:
        """Restore ``sequence`` to match timeline segment order."""
        if not self._snapshot.is_trim_mode:
            return False
        timeline_seq = tuple(seg.id for seg in self._snapshot.segments)
        return self.set_sequence(timeline_seq, record_undo=record_undo)

    # -- Serialization & Bulk Restore -----------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return self._snapshot.to_dict()

    def load_snapshot(
        self,
        snapshot: TrimSnapshot,
        *,
        record_undo: bool = False,
        clear_history: bool = False,
    ) -> bool:
        """Load a ``TrimSnapshot`` into the model, sanitized against current duration."""
        normalized = _normalize_snapshot(
            enabled=snapshot.enabled,
            segments=snapshot.segments,
            active_segment_id=snapshot.active_segment_id,
            sequence=snapshot.sequence,
            duration_ms=self._duration_ms,
            export_mode=snapshot.export_mode,
        )
        if clear_history:
            self._undo_stack.clear()
            self._redo_stack.clear()
        return self._apply_new_snapshot(
            normalized,
            record_undo=record_undo,
            source="load_snapshot",
            allow_noop_history=clear_history,
        )

    def load_dict(
        self,
        data: Mapping[str, Any] | None,
        *,
        record_undo: bool = False,
        clear_history: bool = False,
    ) -> bool:
        """Load legacy or Multi-Trim state from a dict."""
        snap = snapshot_from_dict(data, duration_ms=self._duration_ms)
        return self.load_snapshot(snap, record_undo=record_undo, clear_history=clear_history)
