"""Persistent user-defined tags for Clips Manager, Rendered videos, and Screenshots.

Pure Python storage backed by a JSON file next to user settings (never inside a
disposable cache folder). Has no Qt dependencies so core logic and tests stay light.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
from typing import Iterable
import uuid

from steempeg.infra import cache

_log = logging.getLogger(__name__)

TAG_SCOPES: tuple[str, ...] = ("clips", "rendered", "screenshots")
UNTAGGED_FILTER_KEY = "__untagged__"

TAG_COLOR_PRESETS: tuple[str, ...] = (
    "#f06565",  # coral red
    "#f5a623",  # amber
    "#e6c84c",  # warm yellow
    "#4cd97b",  # mint green
    "#2ec4b6",  # teal
    "#4aa3ff",  # sky blue
    "#6e85ff",  # periwinkle
    "#b29ae7",  # steempeg lavender
    "#e856b8",  # magenta
    "#ff7aa2",  # rose pink
    "#9aa4b2",  # slate
    "#d8dde6",  # silver
)

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_CLIP_DIR_PREFIXES = ("clip_", "bg_", "fg_")
_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class TagDef:
    """Single tag definition (stable ID, display name, hex color)."""

    id: str
    name: str
    color: str


def normalize_hex_color(color: str | None, *, fallback: str = "#b29ae7") -> str:
    """Return a validated lowercase ``#rrggbb`` hex color, or ``fallback``."""
    raw = str(color or "").strip()
    if raw and not raw.startswith("#") and len(raw) == 6:
        raw = "#" + raw
    if _HEX_COLOR_RE.match(raw):
        return raw.lower()
    return fallback.lower()


def normalize_tag_item_key(scope: str, path: str) -> str:
    """Stable lookup key for a library item within ``scope``.

    Steam clip folders use globally unique ``clip_…`` / ``bg_…`` / ``fg_…``
    basenames, so keying clips by basename keeps tags attached even when a
    library root is moved or normalized differently.
    """
    raw = str(path or "").strip()
    if not raw:
        return ""
    norm = os.path.normpath(raw)
    if scope == "clips":
        trimmed = norm.rstrip("\\/")
        base = os.path.basename(trimmed)
        if base and base.lower().startswith(_CLIP_DIR_PREFIXES):
            return base.lower()
    return os.path.normcase(norm)


def _validate_scope(scope: str) -> str:
    key = str(scope or "").strip().lower()
    if key not in TAG_SCOPES:
        raise ValueError(f"Unknown tag scope: {scope!r}")
    return key


class LibraryTagStore:
    """JSON-backed store of tag definitions and item assignments across all tabs."""

    def __init__(self, path: str | None = None) -> None:
        self._path = str(path) if path else None
        self._tags: list[TagDef] = []
        self._tags_by_id: dict[str, TagDef] = {}
        self._assignments: dict[str, dict[str, list[str]]] = {
            scope: {} for scope in TAG_SCOPES
        }
        if self._path:
            self.load()

    @property
    def path(self) -> str | None:
        return self._path

    def load(self) -> None:
        """Load tags and assignments from disk, ignoring corrupt or unknown entries."""
        self._tags = []
        self._tags_by_id = {}
        self._assignments = {scope: {} for scope in TAG_SCOPES}
        if not self._path or not os.path.isfile(self._path):
            return
        data = cache.read_json(self._path, default=None)
        if not isinstance(data, dict):
            _log.warning("library_tags.json is unreadable; starting empty")
            return

        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        raw_tags = data.get("tags")
        if isinstance(raw_tags, list):
            for entry in raw_tags:
                if not isinstance(entry, dict):
                    continue
                tag_id = str(entry.get("id") or "").strip()
                name = str(entry.get("name") or "").strip()
                if not tag_id or not name:
                    continue
                name_key = name.casefold()
                if tag_id in seen_ids or name_key in seen_names:
                    continue
                color = normalize_hex_color(entry.get("color"))
                tag = TagDef(id=tag_id, name=name, color=color)
                self._tags.append(tag)
                self._tags_by_id[tag_id] = tag
                seen_ids.add(tag_id)
                seen_names.add(name_key)

        raw_assignments = data.get("assignments")
        if isinstance(raw_assignments, dict):
            for scope in TAG_SCOPES:
                scope_map = raw_assignments.get(scope)
                if not isinstance(scope_map, dict):
                    continue
                cleaned: dict[str, list[str]] = {}
                for raw_key, raw_ids in scope_map.items():
                    key = str(raw_key or "").strip()
                    if not key or not isinstance(raw_ids, list):
                        continue
                    valid_ids: list[str] = []
                    seen_item_ids: set[str] = set()
                    for tid in raw_ids:
                        sid = str(tid or "").strip()
                        if sid in self._tags_by_id and sid not in seen_item_ids:
                            valid_ids.append(sid)
                            seen_item_ids.add(sid)
                    if valid_ids:
                        cleaned[key] = valid_ids
                self._assignments[scope] = cleaned

    def save(self) -> bool:
        """Persist current tags and assignments atomically when backed by a file."""
        if not self._path:
            return True
        payload = {
            "version": _SCHEMA_VERSION,
            "tags": [
                {"id": tag.id, "name": tag.name, "color": tag.color}
                for tag in self._tags
            ],
            "assignments": {
                scope: dict(self._assignments[scope]) for scope in TAG_SCOPES
            },
        }
        return cache.write_json(self._path, payload)

    def list_tags(self) -> list[TagDef]:
        return list(self._tags)

    def get_tag(self, tag_id: str) -> TagDef | None:
        return self._tags_by_id.get(str(tag_id or "").strip())

    def find_by_name(self, name: str) -> TagDef | None:
        target = str(name or "").strip().casefold()
        if not target:
            return None
        for tag in self._tags:
            if tag.name.casefold() == target:
                return tag
        return None

    def next_preset_color(self) -> str:
        """Pick the first unused preset color, cycling if all 12 are already used."""
        used = {tag.color.lower() for tag in self._tags}
        for color in TAG_COLOR_PRESETS:
            if color.lower() not in used:
                return color.lower()
        return TAG_COLOR_PRESETS[len(self._tags) % len(TAG_COLOR_PRESETS)].lower()

    def create_tag(self, name: str, color: str | None = None) -> TagDef:
        clean_name = " ".join(str(name or "").split())
        if not clean_name:
            raise ValueError("Tag name cannot be empty.")
        if self.find_by_name(clean_name) is not None:
            raise ValueError(f"Tag '{clean_name}' already exists.")
        tag_color = (
            normalize_hex_color(color) if color is not None else self.next_preset_color()
        )
        tag_id = f"tag_{uuid.uuid4().hex[:8]}"
        while tag_id in self._tags_by_id:
            tag_id = f"tag_{uuid.uuid4().hex[:8]}"
        tag = TagDef(id=tag_id, name=clean_name, color=tag_color)
        self._tags.append(tag)
        self._tags_by_id[tag_id] = tag
        self.save()
        return tag

    def rename_tag(self, tag_id: str, new_name: str) -> TagDef:
        tid = str(tag_id or "").strip()
        existing = self._tags_by_id.get(tid)
        if existing is None:
            raise KeyError(f"Unknown tag ID: {tid!r}")
        clean_name = " ".join(str(new_name or "").split())
        if not clean_name:
            raise ValueError("Tag name cannot be empty.")
        collision = self.find_by_name(clean_name)
        if collision is not None and collision.id != tid:
            raise ValueError(f"Tag '{clean_name}' already exists.")
        if clean_name == existing.name:
            return existing
        updated = TagDef(id=existing.id, name=clean_name, color=existing.color)
        self._replace_tag(updated)
        self.save()
        return updated

    def recolor_tag(self, tag_id: str, color: str) -> TagDef:
        tid = str(tag_id or "").strip()
        existing = self._tags_by_id.get(tid)
        if existing is None:
            raise KeyError(f"Unknown tag ID: {tid!r}")
        tag_color = normalize_hex_color(color, fallback=existing.color)
        if tag_color == existing.color:
            return existing
        updated = TagDef(id=existing.id, name=existing.name, color=tag_color)
        self._replace_tag(updated)
        self.save()
        return updated

    def _replace_tag(self, updated: TagDef) -> None:
        self._tags_by_id[updated.id] = updated
        self._tags = [
            updated if tag.id == updated.id else tag for tag in self._tags
        ]

    def delete_tag(self, tag_id: str) -> int:
        """Delete a tag and strip it from all scopes. Returns affected item count."""
        tid = str(tag_id or "").strip()
        if tid not in self._tags_by_id:
            return 0
        self._tags = [tag for tag in self._tags if tag.id != tid]
        del self._tags_by_id[tid]
        affected = 0
        for scope in TAG_SCOPES:
            scope_map = self._assignments[scope]
            to_delete: list[str] = []
            for key, ids in scope_map.items():
                if tid in ids:
                    affected += 1
                    remaining = [x for x in ids if x != tid]
                    if remaining:
                        scope_map[key] = remaining
                    else:
                        to_delete.append(key)
            for key in to_delete:
                del scope_map[key]
        self.save()
        return affected

    def _item_key_set(self, scope: str, path: str) -> set[str]:
        key = normalize_tag_item_key(scope, path)
        if not key:
            return set()
        return set(self._assignments[scope].get(key) or ())

    def tag_ids_for_item(self, scope: str, path: str) -> list[str]:
        """Return valid assigned tag IDs for one item in store order."""
        valid_scope = _validate_scope(scope)
        assigned = self._item_key_set(valid_scope, path)
        if not assigned:
            return []
        return [tag.id for tag in self._tags if tag.id in assigned]

    def tags_for_item(self, scope: str, path: str) -> list[TagDef]:
        valid_scope = _validate_scope(scope)
        assigned = self._item_key_set(valid_scope, path)
        if not assigned:
            return []
        return [tag for tag in self._tags if tag.id in assigned]

    def tag_badges_for_item(self, scope: str, path: str) -> list[tuple[str, str]]:
        """Return ``[(name, color), ...]`` tuples ready for card rendering."""
        return [(tag.name, tag.color) for tag in self.tags_for_item(scope, path)]

    def set_tag_on_items(
        self, scope: str, paths: Iterable[str], tag_id: str, enabled: bool
    ) -> bool:
        """Assign or remove ``tag_id`` across multiple items. Saves once if changed."""
        valid_scope = _validate_scope(scope)
        tid = str(tag_id or "").strip()
        if tid not in self._tags_by_id:
            return False
        scope_map = self._assignments[valid_scope]
        changed = False
        for path in paths:
            key = normalize_tag_item_key(valid_scope, path)
            if not key:
                continue
            current = list(scope_map.get(key) or ())
            if enabled:
                if tid not in current:
                    current.append(tid)
                    scope_map[key] = current
                    changed = True
            else:
                if tid in current:
                    remaining = [x for x in current if x != tid]
                    if remaining:
                        scope_map[key] = remaining
                    else:
                        scope_map.pop(key, None)
                    changed = True
        if changed:
            self.save()
        return changed

    def selection_tag_state(
        self, scope: str, paths: Iterable[str], tag_id: str
    ) -> str:
        """Return ``'all'``, ``'some'``, or ``'none'`` for ``tag_id`` over ``paths``."""
        valid_scope = _validate_scope(scope)
        tid = str(tag_id or "").strip()
        if tid not in self._tags_by_id:
            return "none"
        scope_map = self._assignments[valid_scope]
        keys = [normalize_tag_item_key(valid_scope, p) for p in paths]
        keys = [k for k in keys if k]
        if not keys:
            return "none"
        hits = sum(1 for k in keys if tid in (scope_map.get(k) or ()))
        if hits == 0:
            return "none"
        if hits == len(keys):
            return "all"
        return "some"

    def toggle_tag_on_items(
        self, scope: str, paths: Iterable[str], tag_id: str
    ) -> bool:
        """Toggle ``tag_id`` across ``paths``; returns the new enabled state."""
        path_list = list(paths)
        currently_all = self.selection_tag_state(scope, path_list, tag_id) == "all"
        enable = not currently_all
        self.set_tag_on_items(scope, path_list, tag_id, enable)
        return enable

    def counts_for_scope(
        self, scope: str, item_paths: Iterable[str]
    ) -> dict[str, int]:
        """Count how many items in ``item_paths`` carry each tag ID."""
        valid_scope = _validate_scope(scope)
        scope_map = self._assignments[valid_scope]
        counts = {tag.id: 0 for tag in self._tags}
        seen_keys: set[str] = set()
        for path in item_paths:
            key = normalize_tag_item_key(valid_scope, path)
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            for tid in scope_map.get(key) or ():
                if tid in counts:
                    counts[tid] += 1
        return counts

    def total_usage_count(self, tag_id: str) -> int:
        """Count total stored assignments for ``tag_id`` across all three scopes."""
        tid = str(tag_id or "").strip()
        if tid not in self._tags_by_id:
            return 0
        total = 0
        for scope in TAG_SCOPES:
            for ids in self._assignments[scope].values():
                if tid in ids:
                    total += 1
        return total

    def item_matches_tag_filter(
        self, scope: str, path: str, selected_tag_ids: set[str] | None
    ) -> bool:
        """Whether an item matches a tag filter set (supporting ``UNTAGGED_FILTER_KEY``)."""
        if selected_tag_ids is None:
            return True
        if not selected_tag_ids:
            return False
        item_ids = self.tag_ids_for_item(scope, path)
        if not item_ids:
            return UNTAGGED_FILTER_KEY in selected_tag_ids
        return bool(set(item_ids) & selected_tag_ids)
