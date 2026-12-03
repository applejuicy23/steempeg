"""Adaptive player-footer chrome: Trim tools + marker pill placement.

Trim/Cancel always stays on the footer baseline. Compression order when Trim
is ON and the L/R splitters squeeze the player column:

1. First — Trim tools pill (cut start / cut end / reset) drops under Trim
   (Cancel). Rearrange; do not shrink chips.
2. Only later — if the right rail is still too close to the centered
   timestamp / play / ±15s dials, marker + marker-settings drop under the
   theater/fullscreen pill.

When both pills sit on the shared bottom row, markers share the same Y as
the trim-tool circles. Markers alone under theater/fs stay anchored to that
cluster.

Portable shell (``_portable_shell``): markers stay inline at the startup scale;
trim tools use the same width/crowding drop-below rule as desktop (narrow shell
or crowded right rail). Desktop compressed width keeps the adaptive two-step
squeeze above.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QHBoxLayout, QSpacerItem, QSizePolicy, QWidget

# Steam Deck landscape and similarly narrow shells.
_NARROW_SHELL_W = 1280
_DROP_GAP_PX = 10
# Gap between trim tools and Trim / marker cluster when markers are stacked.
_TRIM_LEFT_NUDGE_PX = 28
# Hard gap when both overlays share the bottom row (nudge alone is too small).
_OVERLAY_PAIR_GAP_PX = 12


def _is_portable_shell(app) -> bool:
    return bool(getattr(app, "_portable_shell", False))


def schedule_sync_trim_tools_placement(app) -> None:
    """Coalesce placement to the next event-loop tick.

    Footer ``resizeEvent`` (and live splitter drags) often run before Cancel /
    theater geometry has settled. Syncing immediately parks the below-Trim
    overlay on a stale mapTo — clamped to the right edge until minimize or a
    marker-gear resync. One deferred pass matches the settled layout.
    """
    from PySide6.QtCore import QTimer

    if getattr(app, "_trim_tools_sync_pending", False):
        return
    app._trim_tools_sync_pending = True

    def _run() -> None:
        app._trim_tools_sync_pending = False
        try:
            sync_trim_tools_placement(app)
        except Exception:
            pass

    QTimer.singleShot(0, _run)


def sync_trim_tools_placement(app) -> None:
    """Sync Trim tools then marker pill for the current footer width."""
    trim = getattr(app, "btn_trim", None)
    tools = getattr(app, "trim_tools_pill", None)
    markers = getattr(app, "marker_pill", None)
    if trim is None or tools is None:
        return

    # Tear down legacy VBox cluster from the first portable trim attempt.
    _dissolve_legacy_cluster(app, trim, tools)

    # Compress priority: tools first, markers only after tools have dropped.
    want_below = _should_drop_below(app)
    mode = getattr(app, "_trim_tools_placement", None)

    if want_below:
        if mode != "below":
            _place_tools_below(app, trim, tools)
        elif tools.isVisible() or _trim_mode_active(app):
            _reposition_tools_below(app, trim, tools)
    else:
        if mode != "left":
            _place_tools_left(app, trim, tools)

    active = _trim_mode_active(app)
    _apply_trim_tools_visibility(app, tools, trim, active)
    if active:
        _ensure_footer_overlay_visible(tools)

    if active and getattr(app, "_trim_tools_placement", None) == "below":
        _reposition_tools_below(app, trim, tools)
        tools.show()
        tools.raise_()

    if markers is not None:
        _sync_marker_pill_placement(app, markers)

    # Nudge depends on final marker placement — running it earlier left a 28px
    # hole between tools and Cancel after markers returned inline (FS / resize).
    _sync_trim_tools_nudge(app, tools, trim, active)

    # Markers may have just stacked — re-check so tools cannot stay inline under
    # the center while markers sit on the bottom row alone.
    if (
        active
        and getattr(app, "_marker_pill_placement", None) == "below"
        and getattr(app, "_trim_tools_placement", None) != "below"
    ):
        _place_tools_below(app, trim, tools)
        tools.show()
        _ensure_footer_overlay_visible(tools)
        _reposition_tools_below(app, trim, tools)

    # Markers under theater first, then tools shift left if they would overlap.
    _finalize_overlay_bottom_row(app)


def _apply_trim_tools_visibility(app, tools: QWidget, trim: QWidget, active: bool) -> None:
    """Show/hide trim tools with a short fade (works for left and below)."""
    from steempeg.ui.player.controls.footer_pill_anim import animate_footer_overlay_widget

    was = bool(tools.isVisible())
    if active and was:
        return
    if (not active) and (not was):
        return

    if active:
        # Layout first so geometry/sizeHint are correct, then fade in.
        tools.setVisible(True)
        if getattr(app, "_trim_tools_placement", None) == "below":
            _reposition_tools_below(app, trim, tools)
        animate_footer_overlay_widget(tools, show=True)
    else:
        animate_footer_overlay_widget(tools, show=False)


def _ensure_footer_overlay_visible(widget: QWidget) -> None:
    """Undo a stopped fade that left opacity at 0 while still ``isVisible``."""
    if widget is None:
        return
    if getattr(widget, "_footer_overlay_anim", None) is not None:
        return
    from PySide6.QtWidgets import QGraphicsOpacityEffect

    fx = widget.graphicsEffect()
    if isinstance(fx, QGraphicsOpacityEffect) and float(fx.opacity()) < 0.99:
        widget.setGraphicsEffect(None)
    widget.show()


def ensure_adaptive_trim_hook(app) -> None:
    """Wire footer resize → placement sync (idempotent)."""
    row = getattr(app, "_footer_controls_row", None)
    if row is None or getattr(row, "_trim_tools_hooked", False):
        return
    row.on_resized = lambda: schedule_sync_trim_tools_placement(app)
    row._trim_tools_hooked = True


def _trim_mode_active(app) -> bool:
    canvas = getattr(getattr(app, "custom_timeline", None), "canvas", None)
    if canvas is not None and bool(getattr(canvas, "is_trim_mode", False)):
        return True
    trim = getattr(app, "btn_trim", None)
    if trim is None:
        return False
    return "cancel" in (trim.text() or "").lower()


def _packed_right_width(app, *, include_tools: bool, include_markers: bool) -> int:
    """Width of the inline controls at the current scale and layout spacing."""
    widths = []
    names: list[str] = []
    if include_markers:
        names.extend(("btn_add_marker", "btn_marker_settings", "marker_pill"))
    names.extend(("btn_screenshot", "btn_trim", "btn_portable_render", "pill_container"))
    if include_tools:
        names.insert(0, "trim_tools_pill")

    seen: set[int] = set()
    for name in names:
        wdg = getattr(app, name, None)
        if wdg is None or (wdg.isHidden() and name != "trim_tools_pill"):
            continue
        wid = id(wdg)
        if wid in seen:
            continue
        # marker_pill already spans add+settings — prefer the pill once.
        if name in ("btn_add_marker", "btn_marker_settings") and getattr(
            app, "marker_pill", None
        ) is not None:
            continue
        seen.add(wid)
        widths.append(max(wdg.minimumWidth(), min(wdg.sizeHint().width(), wdg.maximumWidth())))
    trim = getattr(app, "btn_trim", None)
    _, layout = _right_host(trim) if trim is not None else (None, None)
    spacing = max(0, layout.spacing()) if layout is not None else 0
    margin = layout.contentsMargins().right() if layout is not None else 0
    return sum(widths) + spacing * max(0, len(widths) - 1) + margin


def _usable_right_half(app) -> int:
    row = getattr(app, "_footer_controls_row", None)
    if row is None or row.width() <= 0:
        return 0
    return row.right_rail_budget()


def _should_drop_below(app) -> bool:
    """Tight width / crowded right rail → tools under Trim.

    First compress step when Trim is ON — drop tools when the window is narrow
    or the right chrome would collide with the centered timer. Markers already
    stacked below are excluded from packed width so tools can still decide
    independently. Portable uses the same rule; markers never stack there.

    Once markers have stacked, tools must stay below too — otherwise they return
    to the inline rail and vanish under the centered play/timer (Ignored overflow).
    """
    if (
        _trim_mode_active(app)
        and getattr(app, "_marker_pill_placement", None) == "below"
    ):
        return True

    ui = getattr(app, "ui", None)
    win_w = int(ui.width()) if ui is not None else 0
    if win_w <= _NARROW_SHELL_W:
        return True

    row = getattr(app, "_footer_controls_row", None)
    tools = getattr(app, "trim_tools_pill", None)
    if row is None or tools is None or row.width() <= 0:
        return False

    markers_below = getattr(app, "_marker_pill_placement", None) == "below"
    packed = _packed_right_width(
        app,
        include_tools=True,
        include_markers=not markers_below,
    )
    usable = _usable_right_half(app)
    return packed > usable


def _should_stack_markers(app) -> bool:
    """Stack markers only after tools have already relieved the rail.

    Portable uses the same collision check when live scaling enlarges the row.
    Ignore trim-tools width (they sit under Trim or are hidden) so markers
    do not drop earlier than the tools pill.
    """
    row = getattr(app, "_footer_controls_row", None)
    portable = _is_portable_shell(app)
    if portable and (row is None or not row.has_enlarged_interface()):
        return False

    ui = getattr(app, "ui", None)
    win_w = int(ui.width()) if ui is not None else 0
    if not portable and win_w <= _NARROW_SHELL_W:
        return True

    markers = getattr(app, "marker_pill", None)
    if row is None or markers is None or row.width() <= 0:
        return False

    # While Trim is on and tools still belong inline, prefer dropping tools
    # first — do not stack markers in the same squeeze step.
    if _trim_mode_active(app) and getattr(app, "_trim_tools_placement", None) != "below":
        if _should_drop_below(app):
            return False

    # Tools are excluded: either already below, not active, or not needed yet.
    packed = _packed_right_width(
        app, include_tools=False, include_markers=True
    )
    return packed > _usable_right_half(app)


def _sync_marker_pill_placement(app, markers: QWidget) -> None:
    pill = getattr(app, "pill_container", None)
    if pill is None:
        return

    want_below = _should_stack_markers(app)
    mode = getattr(app, "_marker_pill_placement", None)

    if want_below:
        if mode != "below":
            _place_markers_below(app, markers, pill)
        else:
            _reposition_markers_below(app, markers, pill)
    else:
        if mode != "inline":
            _place_markers_inline(app, markers)


def _right_host(trim: QWidget) -> tuple[QWidget | None, QHBoxLayout | None]:
    host = trim.parentWidget()
    while host is not None:
        lay = host.layout()
        if isinstance(lay, QHBoxLayout):
            return host, lay
        host = host.parentWidget()
    return None, None


def _dissolve_legacy_cluster(app, trim: QWidget, tools: QWidget) -> None:
    cluster = getattr(app, "_portable_trim_cluster", None)
    if cluster is None:
        return
    host, layout = _right_host(cluster) if cluster.parentWidget() else (None, None)
    if layout is None:
        host, layout = _right_host(trim)
    if layout is None:
        app._portable_trim_cluster = None
        app._portable_trim_stacked = False
        return

    idx = layout.indexOf(cluster)
    cl = cluster.layout()
    if cl is not None:
        if cl.indexOf(tools) >= 0:
            cl.removeWidget(tools)
        if cl.indexOf(trim) >= 0:
            cl.removeWidget(trim)
    if idx >= 0:
        layout.removeWidget(cluster)
        layout.insertWidget(idx, trim, 0, Qt.AlignmentFlag.AlignVCenter)
    cluster.deleteLater()
    app._portable_trim_cluster = None
    app._portable_trim_stacked = False
    if getattr(app, "_trim_tools_placement", None) is None:
        app._trim_tools_placement = None  # force re-place next


def _clear_trim_tools_nudge(app, trim: QWidget | None = None) -> None:
    """Drop the tools↔Cancel spacer if it is still in the right rail."""
    spacer = getattr(app, "_trim_tools_nudge_spacer", None)
    if spacer is None:
        return
    host_trim = trim if trim is not None else getattr(app, "btn_trim", None)
    if host_trim is not None:
        _host, layout = _right_host(host_trim)
        if layout is not None:
            layout.removeItem(spacer)
    app._trim_tools_nudge_spacer = None


def _place_tools_left(app, trim: QWidget, tools: QWidget) -> None:
    host, layout = _right_host(trim)
    if host is None or layout is None:
        return

    _clear_trim_tools_nudge(app, trim)

    if tools.parentWidget() is not host:
        tools.setParent(host)

    # Clear drop-below fixed size so the pill can layout normally again.
    tools.setMinimumSize(0, 0)
    tools.setMaximumSize(16777215, 16777215)

    if layout.indexOf(tools) >= 0:
        layout.removeWidget(tools)

    trim_idx = layout.indexOf(trim)
    if trim_idx < 0:
        layout.addWidget(trim, 0, Qt.AlignmentFlag.AlignVCenter)
        trim_idx = layout.indexOf(trim)

    layout.insertWidget(trim_idx, tools, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    app._trim_tools_placement = "left"


def _place_tools_below(app, trim: QWidget, tools: QWidget) -> None:
    host, layout = _right_host(trim)
    _clear_trim_tools_nudge(app, trim)
    if layout is not None and layout.indexOf(tools) >= 0:
        layout.removeWidget(tools)
    if layout is not None:
        layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    overlay = _overlay_host(app, trim)
    tools.setParent(overlay)
    app._trim_tools_placement = "below"
    _reposition_tools_below(app, trim, tools)


def _overlay_host(app, trim: QWidget) -> QWidget:
    footer = getattr(app, "player_footer_frame", None)
    if footer is not None:
        return footer
    row = getattr(app, "_footer_controls_row", None)
    if row is not None:
        return row
    return trim.window()


def _tools_left_nudge(app) -> int:
    if getattr(app, "_marker_pill_placement", None) != "below":
        return 0
    return _TRIM_LEFT_NUDGE_PX


def _overlay_content_x_bounds(overlay: QWidget, tw: int) -> tuple[int, int]:
    """Keep below-Trim overlays inside the footer's content margins."""
    left = 0
    right = 0
    try:
        m = overlay.contentsMargins()
        left = int(m.left())
        right = int(m.right())
    except Exception:
        pass
    max_x = max(left, overlay.width() - right - tw)
    return left, max_x


def _reposition_tools_below(app, trim: QWidget, tools: QWidget) -> None:
    if getattr(app, "_trim_tools_placement", None) != "below":
        return
    overlay = tools.parentWidget()
    if overlay is None:
        return

    hint = tools.sizeHint()
    tw = max(hint.width(), tools.minimumSizeHint().width(), 120)
    th = max(hint.height(), tools.minimumSizeHint().height(), 40)
    bottom_center = trim.mapTo(
        overlay, QPoint(trim.width() // 2, trim.height())
    )
    x = int(bottom_center.x() - tw // 2) - _tools_left_nudge(app)
    y = int(bottom_center.y() + _DROP_GAP_PX)
    lo, hi = _overlay_content_x_bounds(overlay, tw)
    x = max(lo, min(x, hi))
    tools.setGeometry(x, y, tw, th)
    tools.raise_()


def _finalize_overlay_bottom_row(app) -> None:
    """Markers under theater/fs; tools under Cancel; same Y; no overlap."""
    markers = getattr(app, "marker_pill", None)
    tools = getattr(app, "trim_tools_pill", None)
    pill = getattr(app, "pill_container", None)
    trim = getattr(app, "btn_trim", None)

    markers_below = (
        markers is not None
        and getattr(app, "_marker_pill_placement", None) == "below"
        and markers.isVisible()
    )
    tools_below = (
        tools is not None
        and getattr(app, "_trim_tools_placement", None) == "below"
        and tools.isVisible()
        and _trim_mode_active(app)
    )
    if not markers_below and not tools_below:
        return

    marker_rect = None
    teleporting = markers_below and getattr(markers, "_footer_geom_anim", None) is not None
    if markers_below and pill is not None:
        _reposition_markers_below(app, markers, pill)
        marker_rect = (
            _markers_below_target_rect(app, markers, pill)
            if teleporting or getattr(markers, "_footer_geom_anim", None) is not None
            else markers.geometry()
        )
        markers.raise_()

    if tools_below and trim is not None:
        _reposition_tools_below(app, trim, tools)
        if marker_rect is not None and markers.parentWidget() is tools.parentWidget():
            limit = marker_rect.x() - _OVERLAY_PAIR_GAP_PX
            if tools.x() + tools.width() > limit:
                overlay = tools.parentWidget()
                lo = 0
                if overlay is not None:
                    lo, _ = _overlay_content_x_bounds(overlay, tools.width())
                tools.move(max(lo, limit - tools.width()), tools.y())
        tools.raise_()

    # Same baseline when both visible (skip while marker teleport owns geometry).
    if (
        markers_below
        and tools_below
        and getattr(markers, "_footer_geom_anim", None) is None
    ):
        th = max(tools.height(), 1)
        mh = max(markers.height(), 1)
        markers.move(markers.x(), int(tools.y() + (th - mh) // 2))
        markers.raise_()
    elif markers_below and pill is not None:
        _reposition_markers_below(app, markers, pill)
        markers.raise_()


def _sync_trim_tools_nudge(app, tools: QWidget, trim: QWidget, active: bool) -> None:
    """When markers sit under theater/fs, keep left-of-Trim tools clear of them."""
    host, layout = _right_host(trim)
    if layout is None:
        return

    want = (
        active
        and getattr(app, "_trim_tools_placement", None) == "left"
        and getattr(app, "_marker_pill_placement", None) == "below"
        and tools.isVisible()
    )
    spacer = getattr(app, "_trim_tools_nudge_spacer", None)

    if not want:
        _clear_trim_tools_nudge(app, trim)
        return

    tools_idx = layout.indexOf(tools)
    trim_idx = layout.indexOf(trim)
    if tools_idx < 0 or trim_idx < 0 or tools_idx >= trim_idx:
        _clear_trim_tools_nudge(app, trim)
        return

    if spacer is None:
        spacer = QSpacerItem(
            _TRIM_LEFT_NUDGE_PX,
            1,
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Minimum,
        )
        app._trim_tools_nudge_spacer = spacer

    # Spacer between tools and Trim pushes tools left on a right-aligned rail.
    layout.removeItem(spacer)
    trim_idx = layout.indexOf(trim)
    if trim_idx >= 0:
        layout.insertItem(trim_idx, spacer)


def _place_markers_below(app, markers: QWidget, pill: QWidget) -> None:
    from steempeg.ui.player.controls.footer_pill_anim import animate_geometry_move

    overlay = _overlay_host(app, pill)
    start = None
    if markers.isVisible() and markers.parentWidget() is not None:
        try:
            top_left = markers.mapTo(overlay, QPoint(0, 0))
            sz = markers.size()
            if sz.width() > 0 and sz.height() > 0:
                start = QRect(top_left, sz)
        except RuntimeError:
            start = None

    host, layout = _right_host(pill)
    if layout is not None and layout.indexOf(markers) >= 0:
        layout.removeWidget(markers)
    if layout is not None:
        layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    markers.setParent(overlay)
    if start is not None and start.isValid():
        markers.setGeometry(start)
    markers.show()
    app._marker_pill_placement = "below"
    end = _markers_below_target_rect(app, markers, pill)
    markers.setGeometry(end)
    if start is not None and start.isValid() and end.isValid() and start != end:

        def _after_teleport() -> None:
            try:
                sync_trim_tools_placement(app)
            except Exception:
                pass

        animate_geometry_move(markers, start, end, on_finished=_after_teleport)


def _markers_below_target_rect(app, markers: QWidget, pill: QWidget) -> QRect:
    """Target geometry for markers under theater/fs (overlay coords)."""
    overlay = markers.parentWidget()
    if overlay is None:
        overlay = _overlay_host(app, pill)
    hint = markers.sizeHint()
    mw = max(hint.width(), markers.minimumSizeHint().width(), 90)
    mh = max(hint.height(), markers.minimumSizeHint().height(), 40)
    if markers.width() > 0:
        mw = max(mw, markers.width())
    if markers.height() > 0:
        mh = max(mh, markers.height())
    pill_center = pill.mapTo(overlay, pill.rect().center())
    x = int(pill_center.x() - mw // 2)
    y = _marker_stack_y(app, overlay, pill, mh)
    lo, hi = _overlay_content_x_bounds(overlay, mw)
    x = max(lo, min(x, hi))
    return QRect(x, y, mw, mh)


def _place_markers_inline(app, markers: QWidget) -> None:
    screenshot = getattr(app, "btn_screenshot", None)
    trim = getattr(app, "btn_trim", None)
    pill = getattr(app, "pill_container", None)
    anchor = screenshot or trim or pill
    if anchor is None:
        return
    host, layout = _right_host(anchor)
    if host is None or layout is None:
        return

    geom_anim = getattr(markers, "_footer_geom_anim", None)
    if geom_anim is not None:
        try:
            geom_anim.stop()
        except RuntimeError:
            pass
        markers._footer_geom_anim = None  # type: ignore[attr-defined]

    if markers.parentWidget() is not host:
        markers.setParent(host)

    # Clear overlay fixed geometry so the layout owns size again.
    markers.setMinimumSize(0, 0)
    markers.setMaximumSize(16777215, 16777215)

    if layout.indexOf(markers) >= 0:
        layout.removeWidget(markers)

    # Original order: … marker | screenshot | tools | trim | theater/fs
    if screenshot is not None and layout.indexOf(screenshot) >= 0:
        layout.insertWidget(
            layout.indexOf(screenshot), markers, 0, Qt.AlignmentFlag.AlignVCenter
        )
    elif trim is not None and layout.indexOf(trim) >= 0:
        layout.insertWidget(
            layout.indexOf(trim), markers, 0, Qt.AlignmentFlag.AlignVCenter
        )
    else:
        layout.addWidget(markers, 0, Qt.AlignmentFlag.AlignVCenter)

    layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    app._marker_pill_placement = "inline"
    # Tools↔Cancel nudge is only for markers-below; drop it with the stack.
    if trim is not None:
        _clear_trim_tools_nudge(app, trim)
    markers.show()
    markers.updateGeometry()


def _overlay_row_top_y(app, overlay: QWidget) -> int | None:
    """Top Y of the shared bottom overlay row (Trim/Cancel baseline + gap).

    Trim tools drop from the Trim button bottom, not the taller theater/fs pill.
    Stacked markers must use the same anchor when trim tools are hidden so the
    bottom row stays level across Trim on/off.
    """
    trim = getattr(app, "btn_trim", None)
    if trim is not None and trim.isVisible():
        anchor = trim.mapTo(overlay, QPoint(trim.width() // 2, trim.height()))
        return int(anchor.y() + _DROP_GAP_PX)

    row = getattr(app, "_footer_controls_row", None)
    if row is not None and row.isVisible():
        anchor = row.mapTo(overlay, QPoint(0, row.height()))
        return int(anchor.y() + _DROP_GAP_PX)
    return None


def _overlay_row_height(app) -> int:
    tools = getattr(app, "trim_tools_pill", None)
    markers = getattr(app, "marker_pill", None)
    heights = [40]
    for w in (tools, markers):
        if w is None:
            continue
        if w.height() > 0:
            heights.append(w.height())
        heights.append(w.sizeHint().height())
        heights.append(w.minimumSizeHint().height())
    return max(heights)


def _marker_stack_y(app, overlay: QWidget, pill: QWidget, mh: int) -> int:
    """Y for stacked markers: Trim/Cancel baseline (+ gap), never theater/fs bottom.

    Theater/fs pill is taller than Trim — anchoring under it drops markers too low
    when Trim tools are hidden. Always match the row Trim tools would use.
    """
    del pill  # kept for call-site compatibility
    tools = getattr(app, "trim_tools_pill", None)
    if (
        tools is not None
        and tools.isVisible()
        and getattr(app, "_trim_tools_placement", None) == "below"
        and tools.parentWidget() is overlay
    ):
        th = max(tools.height(), 1)
        return int(tools.y() + (th - mh) // 2)

    row_top = _overlay_row_top_y(app, overlay)
    if row_top is not None:
        return int(row_top + max(0, (_overlay_row_height(app) - mh) // 2))

    # Last resort: still Trim button, not theater/fs.
    trim = getattr(app, "btn_trim", None)
    if trim is not None:
        anchor = trim.mapTo(overlay, QPoint(trim.width() // 2, trim.height()))
        return int(anchor.y() + _DROP_GAP_PX)
    return _DROP_GAP_PX


def _reposition_markers_below(app, markers: QWidget, pill: QWidget) -> None:
    if getattr(app, "_marker_pill_placement", None) != "below":
        return
    if getattr(markers, "_footer_geom_anim", None) is not None:
        return
    if markers.parentWidget() is None:
        return
    markers.setGeometry(_markers_below_target_rect(app, markers, pill))
    markers.raise_()
