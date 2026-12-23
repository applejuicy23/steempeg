"""Qt signal bridge over ``TrimModel`` for timeline, Trim Advanced, and playback.

``TrimStateController`` wraps a single ``TrimModel`` instance so every consumer
(``TimelineCanvas``, the future non-modal Trim Advanced window, and the MPV
playback controller) stays live-synchronized through Qt signals while sharing
one authoritative state and undo/redo history.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from PySide6.QtCore import QObject, Signal

from steempeg.core.trim_model import (
    DEFAULT_MAX_HISTORY,
    DEFAULT_MIN_SEGMENT_MS,
    DEFAULT_SEGMENT_LENGTH_MS,
    TrimChangeEvent,
    TrimModel,
    TrimSegment,
    TrimSnapshot,
)


class TrimStateController(QObject):
    """QObject owner of a ``TrimModel`` exposing fine-grained synchronization signals."""

    # Emitted with the latest TrimSnapshot whenever enabled/segments/active/sequence change.
    state_changed = Signal(object)
    # Emitted with tuple[TrimSegment, ...] when segments, sequence, or enabled state change.
    segments_changed = Signal(object)
    # Emitted with active segment ID (str | None) when the active segment selection changes.
    active_segment_changed = Signal(object)
    # Emitted when Trim Mode switches between off (False) and active (True).
    trim_mode_changed = Signal(bool)
    # Emitted with (can_undo, can_redo) whenever undo/redo availability changes.
    history_changed = Signal(bool, bool)
    # Emitted whenever clip duration_ms changes (for editor bounds/hints).
    duration_changed = Signal(int)
    # Backward-compatible signal mirroring TimelineCanvas.trim_changed(start_ms, end_ms).
    legacy_trim_changed = Signal(int, int)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        duration_ms: int = 0,
        min_segment_ms: int = DEFAULT_MIN_SEGMENT_MS,
        max_history: int = DEFAULT_MAX_HISTORY,
    ) -> None:
        super().__init__(parent)
        self._model = TrimModel(
            duration_ms=duration_ms,
            min_segment_ms=min_segment_ms,
            max_history=max_history,
        )
        self._suppress_legacy_signal = False
        self._last_change_source = ""
        self._model.add_listener(self._on_model_changed)

    @property
    def model(self) -> TrimModel:
        return self._model

    @property
    def snapshot(self) -> TrimSnapshot:
        return self._model.snapshot

    @property
    def duration_ms(self) -> int:
        return self._model.duration_ms

    @property
    def is_trim_mode(self) -> bool:
        return self._model.is_trim_mode

    @property
    def is_multi_trim(self) -> bool:
        return self._model.is_multi_trim

    @property
    def mode(self) -> str:
        return self._model.mode

    @property
    def segments(self) -> tuple[TrimSegment, ...]:
        return self._model.segments

    @property
    def active_segment_id(self) -> str | None:
        return self._model.active_segment_id

    @property
    def active_segment(self) -> TrimSegment | None:
        return self._model.active_segment

    @property
    def sequence(self) -> tuple[str, ...]:
        return self._model.sequence

    @property
    def export_mode(self) -> str:
        return self._model.export_mode

    @property
    def has_custom_sequence(self) -> bool:
        return self._model.has_custom_sequence

    @property
    def has_multi_step_sequence(self) -> bool:
        return self._model.has_multi_step_sequence

    @property
    def ordered_segments(self) -> tuple[TrimSegment, ...]:
        return self._model.snapshot.ordered_segments()

    @property
    def total_duration_ms(self) -> int:
        return self._model.total_duration_ms

    @property
    def active_start_ms(self) -> int:
        return self._model.active_start_ms

    @property
    def active_end_ms(self) -> int:
        return self._model.active_end_ms

    @property
    def primary_start_ms(self) -> int:
        return self._model.primary_start_ms

    @property
    def primary_end_ms(self) -> int:
        return self._model.primary_end_ms

    @property
    def can_undo(self) -> bool:
        return self._model.can_undo

    @property
    def can_redo(self) -> bool:
        return self._model.can_redo

    @property
    def effective_min_segment_ms(self) -> int:
        return self._model.effective_min_segment_ms

    @property
    def last_change_source(self) -> str:
        return self._last_change_source

    def _on_model_changed(self, snapshot: TrimSnapshot, event: TrimChangeEvent) -> None:
        self._last_change_source = str(event.source or "")
        if event.mode_changed:
            self.trim_mode_changed.emit(snapshot.is_trim_mode)
        if event.segments_changed:
            self.segments_changed.emit(snapshot.segments)
        if event.active_changed:
            self.active_segment_changed.emit(snapshot.active_segment_id)
        if event.state_changed:
            self.state_changed.emit(snapshot)
            if (
                not self._suppress_legacy_signal
                and event.segments_changed
                and snapshot.is_trim_mode
                and not self._model.in_edit_transaction
            ):
                active = snapshot.active_segment
                if active is not None:
                    self.legacy_trim_changed.emit(active.start_ms, active.end_ms)
        if event.history_changed:
            self.history_changed.emit(self._model.can_undo, self._model.can_redo)

    # -- Delegated operations -------------------------------------------------

    def set_duration(self, duration_ms: float) -> bool:
        changed = self._model.set_duration(duration_ms)
        if changed:
            self.duration_changed.emit(self._model.duration_ms)
        return changed

    def get_segment(self, segment_id: str | None) -> TrimSegment | None:
        return self._model.get_segment(segment_id)

    def index_of(self, segment_id: str | None) -> int:
        return self._model.index_of(segment_id)

    def neighbor_bounds(self, segment_id: str) -> tuple[int, int] | None:
        return self._model.neighbor_bounds(segment_id)

    def free_gaps(self) -> tuple[tuple[int, int], ...]:
        return self._model.free_gaps()

    def find_free_slot(
        self,
        anchor_ms: float | None = None,
        *,
        preferred_length_ms: int = DEFAULT_SEGMENT_LENGTH_MS,
    ) -> tuple[int, int] | None:
        return self._model.find_free_slot(
            anchor_ms,
            preferred_length_ms=preferred_length_ms,
        )

    def can_add_segment_at(self, ms: float) -> bool:
        return self._model.can_add_segment_at(ms)

    def can_split_at(
        self,
        ms: float,
        segment_id: str | None = None,
        *,
        gap_ms: int = 0,
    ) -> bool:
        return self._model.can_split_at(ms, segment_id=segment_id, gap_ms=gap_ms)

    def next_segment_color(self) -> str:
        return self._model.next_segment_color()

    def enable_default(
        self,
        anchor_ms: float = 0.0,
        *,
        length_ms: int = DEFAULT_SEGMENT_LENGTH_MS,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        return self._model.enable_default(
            anchor_ms=anchor_ms,
            length_ms=length_ms,
            record_undo=record_undo,
        )

    def disable(self, *, record_undo: bool = True) -> bool:
        return self._model.disable(record_undo=record_undo)

    def set_single_range(
        self,
        start_ms: float,
        end_ms: float,
        *,
        color: str | None = None,
        record_undo: bool = True,
        silent_legacy: bool = False,
    ) -> TrimSegment | None:
        prev = self._suppress_legacy_signal
        self._suppress_legacy_signal = silent_legacy
        try:
            return self._model.set_single_range(
                start_ms,
                end_ms,
                color=color,
                record_undo=record_undo,
            )
        finally:
            self._suppress_legacy_signal = prev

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
        return self._model.add_segment(
            start_ms,
            end_ms,
            preferred_length_ms=preferred_length_ms,
            color=color,
            label=label,
            activate=activate,
            clamp=clamp,
            centered=centered,
            record_undo=record_undo,
        )

    def remove_segment(self, segment_id: str, *, record_undo: bool = True) -> bool:
        return self._model.remove_segment(segment_id, record_undo=record_undo)

    def split_segment(
        self,
        segment_id: str | None,
        split_ms: float,
        *,
        gap_ms: int = 0,
        activate_right: bool = True,
        record_undo: bool = True,
    ) -> tuple[TrimSegment, TrimSegment] | None:
        return self._model.split_segment(
            segment_id,
            split_ms,
            gap_ms=gap_ms,
            activate_right=activate_right,
            record_undo=record_undo,
        )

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
        return self._model.update_segment(
            segment_id,
            start_ms=start_ms,
            end_ms=end_ms,
            color=color,
            label=label,
            clamp=clamp,
            record_undo=record_undo,
        )

    def set_active_start_to(
        self,
        pos_ms: float,
        *,
        uno_reverse: bool = True,
        allow_teleport: bool = False,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        return self._model.set_active_start_to(
            pos_ms,
            uno_reverse=uno_reverse,
            allow_teleport=allow_teleport,
            record_undo=record_undo,
        )

    def set_active_end_to(
        self,
        pos_ms: float,
        *,
        uno_reverse: bool = True,
        record_undo: bool = True,
    ) -> TrimSegment | None:
        return self._model.set_active_end_to(
            pos_ms,
            uno_reverse=uno_reverse,
            record_undo=record_undo,
        )

    def set_active_segment(self, segment_id: str | None) -> bool:
        return self._model.set_active_segment(segment_id)

    def set_export_mode(self, mode: str, *, record_undo: bool = True) -> bool:
        return self._model.set_export_mode(mode, record_undo=record_undo)

    def set_sequence(self, segment_ids: Sequence[str], *, record_undo: bool = True) -> bool:
        return self._model.set_sequence(segment_ids, record_undo=record_undo)

    def move_sequence_item(
        self, index: int, delta: int, *, record_undo: bool = True
    ) -> bool:
        return self._model.move_sequence_item(index, delta, record_undo=record_undo)

    def duplicate_sequence_item(self, index: int, *, record_undo: bool = True) -> bool:
        return self._model.duplicate_sequence_item(index, record_undo=record_undo)

    def remove_sequence_item(self, index: int, *, record_undo: bool = True) -> bool:
        return self._model.remove_sequence_item(index, record_undo=record_undo)

    def append_to_sequence(self, segment_id: str, *, record_undo: bool = True) -> bool:
        return self._model.append_to_sequence(segment_id, record_undo=record_undo)

    def reset_sequence(self, *, record_undo: bool = True) -> bool:
        return self._model.reset_sequence(record_undo=record_undo)

    def begin_edit(self) -> None:
        self._model.begin_edit()

    def commit_edit(self, *, emit_legacy: bool = True) -> bool:
        changed = self._model.commit_edit()
        if emit_legacy and changed and self._model.is_trim_mode:
            active = self._model.active_segment
            if active is not None:
                self.legacy_trim_changed.emit(active.start_ms, active.end_ms)
        return changed

    def cancel_edit(self) -> bool:
        return self._model.cancel_edit()

    def undo(self) -> bool:
        return self._model.undo()

    def redo(self) -> bool:
        return self._model.redo()

    def clear_history(self) -> None:
        self._model.clear_history()

    def to_dict(self) -> dict[str, Any]:
        return self._model.to_dict()

    def load_snapshot(
        self,
        snapshot: TrimSnapshot,
        *,
        record_undo: bool = False,
        clear_history: bool = False,
        silent_legacy: bool = True,
    ) -> bool:
        prev = self._suppress_legacy_signal
        self._suppress_legacy_signal = silent_legacy
        try:
            return self._model.load_snapshot(
                snapshot,
                record_undo=record_undo,
                clear_history=clear_history,
            )
        finally:
            self._suppress_legacy_signal = prev

    def load_dict(
        self,
        data: Mapping[str, Any] | None,
        *,
        record_undo: bool = False,
        clear_history: bool = False,
        silent_legacy: bool = True,
    ) -> bool:
        prev = self._suppress_legacy_signal
        self._suppress_legacy_signal = silent_legacy
        try:
            return self._model.load_dict(
                data,
                record_undo=record_undo,
                clear_history=clear_history,
            )
        finally:
            self._suppress_legacy_signal = prev
