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
MAX_NOTE_LENGTH = 500


@dataclass(frozen=True)
class TagDef:
    """Single tag definition (stable ID, display name, hex color)."""

    id: str
    name: str
    color: str


@dataclass(frozen=True)
class ParsedLibrarySearch:
    """Structured representation of a library search query."""

    terms: tuple[str, ...] = ()
    include_tags: tuple[str, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    require_note: bool | None = None
    require_tagged: bool | None = None

    @property
    def is_empty(self) -> bool:
        return (
            not self.terms
            and not self.include_tags
            and not self.exclude_tags
            and self.require_note is None
            and self.require_tagged is None
        )


def _tokenize_search_query(query: str) -> list[str]:
    """Split ``query`` into tokens preserving quoted segments without failing on unclosed quotes."""
    raw = str(query or "")
    tokens: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in raw:
        if ch == '"':
            in_quotes = not in_quotes
            continue
        if ch.isspace() and not in_quotes:
            if buf:
                tokens.append("".join(buf))
                buf = []
            continue
        buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def parse_library_search_query(query: str) -> ParsedLibrarySearch:
    """Parse plain search words plus Discord-style ``tag:``, ``-tag:``, ``has:note``, ``is:untagged``."""
    terms: list[str] = []
    include_tags: list[str] = []
    exclude_tags: list[str] = []
    require_note: bool | None = None
    require_tagged: bool | None = None

    for tok in _tokenize_search_query(query):
        cleaned = tok.strip()
        if not cleaned:
            continue
        low = cleaned.casefold()
        if low.startswith("tag:") and len(cleaned) > 4:
            val = cleaned[4:].strip().casefold()
            if val:
                include_tags.append(val)
            continue
        if low.startswith("-tag:") and len(cleaned) > 5:
            val = cleaned[5:].strip().casefold()
            if val:
                exclude_tags.append(val)
            continue
        if low in ("has:note", "is:noted"):
            require_note = True
            continue
        if low in ("-has:note", "no:note"):
            require_note = False
            continue
        if low in ("is:untagged", "-has:tag"):
            require_tagged = False
            continue
        if low in ("has:tag", "is:tagged"):
            require_tagged = True
            continue
        terms.append(low)

    return ParsedLibrarySearch(
        terms=tuple(terms),
        include_tags=tuple(include_tags),
        exclude_tags=tuple(exclude_tags),
        require_note=require_note,
        require_tagged=require_tagged,
    )


def _normalize_note_text(text: str | None) -> str:
    """Normalize line endings, trim outer whitespace, and cap note length."""
    if text is None:
        return ""
    norm = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(norm) > MAX_NOTE_LENGTH:
        norm = norm[:MAX_NOTE_LENGTH].rstrip()
    return norm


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
        self._notes: dict[str, dict[str, str]] = {scope: {} for scope in TAG_SCOPES}
        if self._path:
            self.load()

    @property
    def path(self) -> str | None:
        return self._path

    def load(self) -> None:
        """Load tags, assignments, and notes from disk, ignoring corrupt or unknown entries."""
        self._tags = []
        self._tags_by_id = {}
        self._assignments = {scope: {} for scope in TAG_SCOPES}
        self._notes = {scope: {} for scope in TAG_SCOPES}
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

        raw_notes = data.get("notes")
        if isinstance(raw_notes, dict):
            for scope in TAG_SCOPES:
                scope_notes = raw_notes.get(scope)
                if not isinstance(scope_notes, dict):
                    continue
                cleaned_notes: dict[str, str] = {}
                for raw_key, raw_text in scope_notes.items():
                    key = str(raw_key or "").strip()
                    if not key or not isinstance(raw_text, str):
                        continue
                    note = _normalize_note_text(raw_text)
                    if note:
                        cleaned_notes[key] = note
                self._notes[scope] = cleaned_notes

    def save(self) -> bool:
        """Persist current tags, assignments, and notes atomically when backed by a file."""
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
            "notes": {
                scope: dict(self._notes[scope]) for scope in TAG_SCOPES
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

    def note_for_item(self, scope: str, path: str) -> str:
        """Return stored note text for one item, or empty string if absent."""
        valid_scope = _validate_scope(scope)
        key = normalize_tag_item_key(valid_scope, path)
        if not key:
            return ""
        return self._notes[valid_scope].get(key, "")

    def has_note(self, scope: str, path: str) -> bool:
        """Whether the given item currently has a non-empty note."""
        return bool(self.note_for_item(scope, path))

    def set_note_on_items(
        self, scope: str, paths: Iterable[str], text: str
    ) -> bool:
        """Set (or clear if empty) the note text on one or more items; saves once."""
        valid_scope = _validate_scope(scope)
        note = _normalize_note_text(text)
        scope_map = self._notes[valid_scope]
        changed = False
        for path in paths:
            key = normalize_tag_item_key(valid_scope, path)
            if not key:
                continue
            prev = scope_map.get(key, "")
            if note:
                if prev != note:
                    scope_map[key] = note
                    changed = True
            else:
                if key in scope_map:
                    del scope_map[key]
                    changed = True
        if changed:
            self.save()
        return changed

    def clear_note_on_items(self, scope: str, paths: Iterable[str]) -> bool:
        """Remove notes from all given items; saves once if anything changed."""
        return self.set_note_on_items(scope, paths, "")

    def note_count_for_scope(self, scope: str, item_paths: Iterable[str]) -> int:
        """Count how many unique items in ``item_paths`` have a stored note."""
        valid_scope = _validate_scope(scope)
        scope_map = self._notes[valid_scope]
        seen_keys: set[str] = set()
        count = 0
        for path in item_paths:
            key = normalize_tag_item_key(valid_scope, path)
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            if scope_map.get(key):
                count += 1
        return count

    def item_matches_search(
        self,
        scope: str,
        path: str,
        query: str | ParsedLibrarySearch,
        *,
        title: str = "",
        extra_texts: Iterable[str] = (),
    ) -> bool:
        """Evaluate a plain/operator search query against title, tags, note, and extra text."""
        parsed = (
            query
            if isinstance(query, ParsedLibrarySearch)
            else parse_library_search_query(query)
        )
        if parsed.is_empty:
            return True

        valid_scope = _validate_scope(scope)
        note = self.note_for_item(valid_scope, path)
        if parsed.require_note is True and not note:
            return False
        if parsed.require_note is False and note:
            return False

        tags = self.tags_for_item(valid_scope, path)
        if parsed.require_tagged is True and not tags:
            return False
        if parsed.require_tagged is False and tags:
            return False

        tag_names_cf = [tag.name.casefold() for tag in tags]
        for inc in parsed.include_tags:
            if not any(inc in tname for tname in tag_names_cf):
                return False
        for exc in parsed.exclude_tags:
            if any(exc in tname for tname in tag_names_cf):
                return False

        if parsed.terms:
            haystack_parts = [str(title or "").casefold()]
            haystack_parts.extend(str(txt or "").casefold() for txt in extra_texts if txt)
            haystack_parts.extend(tag_names_cf)
            if note:
                haystack_parts.append(note.casefold())
            for term in parsed.terms:
                if not any(term in part for part in haystack_parts):
                    return False
        return True
