"""Game Icon & Banner Quality Manager dialog (Low | Medium | High | Banner | Custom)."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steempeg.core import games
from steempeg.core.game_asset_prefs import (
    get_game_banner_override,
    get_game_icon_override,
    import_custom_game_banner,
    import_custom_game_icon,
    reset_all_game_asset_overrides,
    set_game_asset_override,
)
from steempeg.core.library_image_quality import library_image_quality
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.library_styles import install_library_vertical_scrollbar
from steempeg.ui.pro_appearance import accent_color
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup
from steempeg.ui.widgets.dialog_chrome import SteempegDialog

_ICON_TIERS = ("low", "medium", "high")
_BANNER_MODES = (
    ("auto", "Auto"),
    ("low", "Low"),
    ("medium", "Med"),
    ("high", "High"),
    ("custom", "Custom…"),
)
_ROW_HEIGHT = 68
_COL_GAME = 0
_COL_LOW = 1
_COL_MEDIUM = 2
_COL_HIGH = 3
_COL_BANNER = 4
_COL_CUSTOM = 5


def _rounded_pixmap(src: QPixmap, w: int, h: int, radius: float = 6.0) -> QPixmap:
    if src.isNull():
        return src
    scaled = src.scaled(
        w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
    )
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    cropped = scaled.copy(x, y, w, h)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(w), float(h), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


class _IconTierButton(QPushButton):
    """Clickable thumbnail cell for a Low / Medium / High game icon tier."""

    def __init__(self, app_id: str, tier: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.app_id = app_id
        self.tier = tier
        self.setFixedSize(70, 56)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(1)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._thumb = QLabel(self)
        self._thumb.setFixedSize(36, 36)
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb.setStyleSheet("background: transparent; border: none;")
        self._thumb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._dim = QLabel("—", self)
        self._dim.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._dim.setStyleSheet(
            f"background: transparent; border: none; color: {tok.TEXT_MUTED};"
            f" font-family: {tok.FONT_APP}; font-size: 9px;"
        )
        self._dim.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        lay.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._dim, 0, Qt.AlignmentFlag.AlignCenter)

    def refresh(self, cache_dir: str, *, active_override: str, effective_tier: str) -> None:
        path = games.icon_path_for_quality(cache_dir, self.app_id, self.tier)
        if path and os.path.isfile(path):
            img = QImage(path)
            if not img.isNull():
                self._thumb.setPixmap(_rounded_pixmap(QPixmap.fromImage(img), 34, 34, 6.0))
                self._dim.setText(f"{img.width()}×{img.height()}")
            else:
                self._thumb.clear()
                self._dim.setText("err")
        else:
            self._thumb.clear()
            self._dim.setText("—")

        is_explicit = active_override == self.tier
        is_auto_hit = active_override == "auto" and effective_tier == self.tier
        pal = ut.active_palette()
        if is_explicit:
            border = accent_color("#b29ae7")
            bg = pal.bg_elevated
            bw = 2
        elif is_auto_hit:
            border = "#6b5a8e"
            bg = pal.bg_elevated
            bw = 1
        else:
            border = pal.border_subtle
            bg = pal.bg_card
            bw = 1
        self.setStyleSheet(
            f"QPushButton {{ background-color: {bg}; border: {bw}px solid {border};"
            f" border-radius: 7px; }}"
            f"QPushButton:hover {{ border-color: {accent_color('#b29ae7')}; }}"
        )


class _BatchAssetFetchWorker(QThread):
    """Background fetcher populating missing Low/Medium/High icons and banners."""

    game_updated = Signal(str)
    progress = Signal(int, int)

    def __init__(self, cache_dir: str, jobs: list[tuple[str, str, str]], parent=None) -> None:
        super().__init__(parent)
        self._cache_dir = cache_dir
        self._jobs = list(jobs)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        total = len(self._jobs)
        for idx, (app_id, kind, tier) in enumerate(self._jobs, 1):
            if self._cancelled:
                break
            try:
                if kind == "icon":
                    ok = games.download_icon_for_quality(
                        app_id, self._cache_dir, tier, allow_network=True
                    )
                else:
                    ok = games.download_banner_for_quality(
                        app_id, self._cache_dir, tier, allow_network=True
                    )
                if ok:
                    self.game_updated.emit(app_id)
            except Exception:
                pass
            self.progress.emit(idx, total)


class GameAssetsManagerDialog(SteempegDialog):
    """Table manager for per-game Low/Medium/High icons, hero banners, and custom uploads."""

    def __init__(self, app, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            "Game Icons & Banners Manager",
            parent,
            content_margins=(14, 14, 14, 14),
        )
        self._app = app
        self._cache_dir = str(getattr(app, "cache_dir", "") or "")
        self._worker: Optional[_BatchAssetFetchWorker] = None
        self._row_by_app_id: dict[str, int] = {}
        self._games_rows: list[tuple[str, str]] = self._collect_games()

        self.resize(780, 560)
        self.setMinimumSize(640, 420)

        pal = ut.active_palette()
        root = self.content_layout
        root.setSpacing(10)

        # Toolbar
        top = QHBoxLayout()
        top.setSpacing(8)
        self._search = QLineEdit(self)
        self._search.setPlaceholderText("Search game or AppID…")
        self._search.setClearButtonEnabled(True)
        self._search.setStyleSheet(
            f"QLineEdit {{ background: {pal.bg_card}; color: {tok.TEXT_TITLE};"
            f" border: 1px solid {pal.border_subtle}; border-radius: 7px;"
            f" padding: 6px 10px; font-family: {tok.FONT_APP}; font-size: 12px; }}"
            f"QLineEdit:focus {{ border-color: {accent_color('#b29ae7')}; }}"
        )
        self._search.textChanged.connect(self._apply_filter)
        top.addWidget(self._search, 1)

        self._btn_fetch = QPushButton("Fetch missing previews", self)
        self._btn_fetch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_fetch.clicked.connect(self._fetch_missing_visible)
        self._btn_fetch.setStyleSheet(self._toolbar_btn_qss(pal))
        top.addWidget(self._btn_fetch)

        self._btn_reset_all = QPushButton("Reset all to Auto", self)
        self._btn_reset_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reset_all.clicked.connect(self._reset_all)
        self._btn_reset_all.setStyleSheet(self._toolbar_btn_qss(pal))
        top.addWidget(self._btn_reset_all)
        root.addLayout(top)

        # Status hint
        self._status = QLabel(
            "Click Low / Medium / High to pin an icon tier for a game, or pick a banner / custom image. "
            "Changes apply immediately."
        )
        self._status.setWordWrap(True)
        self._status.setStyleSheet(
            f"color: {tok.TEXT_MUTED}; font-size: 11px; font-family: {tok.FONT_APP};"
        )
        root.addWidget(self._status)

        # Table
        self._table = QTableWidget(self)
        self._table.setColumnCount(6)
        self._table.setHorizontalHeaderLabels(["Game", "Low", "Medium", "High", "Banner", "Custom"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._table.setShowGrid(False)
        self._table.setStyleSheet(
            f"QTableWidget {{ background-color: {pal.bg_card}; color: {tok.TEXT_PRIMARY};"
            f" border: 1px solid {pal.border_subtle}; border-radius: 8px;"
            f" font-family: {tok.FONT_APP}; }}"
            f"QHeaderView::section {{ background-color: {pal.bg_elevated}; color: {tok.TEXT_MUTED};"
            f" border: none; border-bottom: 1px solid {pal.border_subtle};"
            f" padding: 6px; font-weight: bold; font-size: 11px; font-family: {tok.FONT_APP}; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {pal.border_subtle}; }}"
        )
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(_COL_GAME, QHeaderView.ResizeMode.Stretch)
        for col, width in (
            (_COL_LOW, 82),
            (_COL_MEDIUM, 82),
            (_COL_HIGH, 82),
            (_COL_BANNER, 206),
            (_COL_CUSTOM, 122),
        ):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self._table.setColumnWidth(col, width)
        install_library_vertical_scrollbar(self._table)
        root.addWidget(self._table, 1)

        # Close row
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_close = QPushButton("Close", self)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(self._toolbar_btn_qss(pal))
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self._populate_rows()

    def _toolbar_btn_qss(self, pal) -> str:
        return (
            f"QPushButton {{ background: {pal.bg_elevated}; color: {tok.TEXT_TITLE};"
            f" border: 1px solid {pal.border_subtle}; border-radius: 7px;"
            f" padding: 6px 12px; font-weight: bold; font-size: 11px; font-family: {tok.FONT_APP}; }}"
            f"QPushButton:hover {{ border-color: {accent_color('#b29ae7')}; }}"
            f"QPushButton:disabled {{ color: {tok.TEXT_MUTED}; }}"
        )

    def _collect_games(self) -> list[tuple[str, str]]:
        names: dict[str, str] = {}
        raw_cache = getattr(self._app, "game_names_cache", None)
        if not isinstance(raw_cache, dict):
            raw_cache = getattr(self._app, "games_cache", None)
        if isinstance(raw_cache, dict):
            for aid, name in raw_cache.items():
                key = str(aid).strip()
                if key.isdigit():
                    names[key] = str(name or f"App {key}").strip() or f"App {key}"

        collect_ids = getattr(self._app, "_collect_library_app_ids", None)
        if callable(collect_ids):
            try:
                for aid in collect_ids() or ():
                    key = str(aid).strip()
                    if key.isdigit() and key not in names:
                        names[key] = games.find_local_steam_game_name(key) or f"App {key}"
            except Exception:
                pass

        if self._cache_dir:
            for base_sub in ("game_icons", "game_banners"):
                base = os.path.join(self._cache_dir, base_sub)
                if not os.path.isdir(base):
                    continue
                for tier in ("low", "medium", "high", "custom"):
                    folder = os.path.join(base, tier)
                    if not os.path.isdir(folder):
                        continue
                    try:
                        for entry in os.scandir(folder):
                            stem = os.path.splitext(entry.name)[0]
                            if stem.isdigit() and stem not in names:
                                names[stem] = f"App {stem}"
                    except OSError:
                        continue

        rows = sorted(names.items(), key=lambda pair: (pair[1].casefold(), pair[0]))
        return rows

    def _populate_rows(self) -> None:
        self._table.setRowCount(len(self._games_rows))
        self._row_by_app_id.clear()
        for row, (app_id, name) in enumerate(self._games_rows):
            self._row_by_app_id[app_id] = row
            self._table.setRowHeight(row, _ROW_HEIGHT)

            game_widget = QWidget(self._table)
            game_widget.setStyleSheet("background: transparent;")
            gl = QVBoxLayout(game_widget)
            gl.setContentsMargins(10, 4, 6, 4)
            gl.setSpacing(2)
            gl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            name_lbl = QLabel(name, game_widget)
            name_lbl.setStyleSheet(
                f"color: {tok.TEXT_TITLE}; font-weight: bold; font-size: 12px;"
                f" background: transparent; border: none; font-family: {tok.FONT_APP};"
            )
            id_lbl = QLabel(f"AppID {app_id}", game_widget)
            id_lbl.setStyleSheet(
                f"color: {tok.TEXT_MUTED}; font-size: 10px;"
                f" background: transparent; border: none; font-family: {tok.FONT_APP};"
            )
            gl.addWidget(name_lbl)
            gl.addWidget(id_lbl)
            self._table.setCellWidget(row, _COL_GAME, game_widget)

            # Store searchable text in hidden table item for convenience.
            self._table.setItem(row, _COL_GAME, QTableWidgetItem(""))

            for col, tier in ((_COL_LOW, "low"), (_COL_MEDIUM, "medium"), (_COL_HIGH, "high")):
                holder = QWidget(self._table)
                holder.setStyleSheet("background: transparent;")
                hl = QHBoxLayout(holder)
                hl.setContentsMargins(4, 4, 4, 4)
                hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                btn = _IconTierButton(app_id, tier, holder)
                btn.clicked.connect(lambda _=False, a=app_id, t=tier: self._select_icon_tier(a, t))
                hl.addWidget(btn)
                holder._tier_btn = btn  # type: ignore[attr-defined]
                self._table.setCellWidget(row, col, holder)

            # Banner cell
            banner_holder = QWidget(self._table)
            banner_holder.setStyleSheet("background: transparent;")
            bl = QHBoxLayout(banner_holder)
            bl.setContentsMargins(6, 4, 6, 4)
            bl.setSpacing(6)
            banner_lbl = QLabel(banner_holder)
            banner_lbl.setFixedSize(104, 34)
            banner_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            banner_lbl.setStyleSheet(
                f"background: {ut.active_palette().bg_elevated}; border-radius: 5px;"
                f" color: {tok.TEXT_MUTED}; font-size: 9px; font-family: {tok.FONT_APP};"
            )
            combo = QComboBox(banner_holder)
            combo.setFixedWidth(82)
            for mode, label in _BANNER_MODES:
                combo.addItem(label, mode)
            apply_dark_combo_popup(combo)
            combo.activated.connect(
                lambda idx, a=app_id, c=combo: self._on_banner_combo_picked(a, c, idx)
            )
            bl.addWidget(banner_lbl)
            bl.addWidget(combo)
            banner_holder._banner_lbl = banner_lbl  # type: ignore[attr-defined]
            banner_holder._banner_combo = combo  # type: ignore[attr-defined]
            self._table.setCellWidget(row, _COL_BANNER, banner_holder)

            # Custom cell
            cust_holder = QWidget(self._table)
            cust_holder.setStyleSheet("background: transparent;")
            cl = QHBoxLayout(cust_holder)
            cl.setContentsMargins(4, 4, 8, 4)
            cl.setSpacing(4)
            pal = ut.active_palette()
            btn_icon = QPushButton("Icon…", cust_holder)
            btn_icon.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_icon.setStyleSheet(self._toolbar_btn_qss(pal))
            btn_icon.clicked.connect(lambda _=False, a=app_id: self._pick_custom_icon(a))
            btn_auto = QPushButton("Auto", cust_holder)
            btn_auto.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_auto.setStyleSheet(self._toolbar_btn_qss(pal))
            btn_auto.clicked.connect(lambda _=False, a=app_id: self._reset_game(a))
            cl.addWidget(btn_icon)
            cl.addWidget(btn_auto)
            self._table.setCellWidget(row, _COL_CUSTOM, cust_holder)

            self._refresh_row(app_id)

    def _refresh_row(self, app_id: str) -> None:
        row = self._row_by_app_id.get(app_id)
        if row is None:
            return
        icon_ov = get_game_icon_override(self._cache_dir, app_id)
        banner_ov = get_game_banner_override(self._cache_dir, app_id)
        active_tier = library_image_quality().key

        for col in (_COL_LOW, _COL_MEDIUM, _COL_HIGH):
            holder = self._table.cellWidget(row, col)
            btn = getattr(holder, "_tier_btn", None)
            if isinstance(btn, _IconTierButton):
                btn.refresh(
                    self._cache_dir,
                    active_override=icon_ov,
                    effective_tier=active_tier,
                )

        banner_holder = self._table.cellWidget(row, _COL_BANNER)
        if banner_holder is not None:
            lbl = getattr(banner_holder, "_banner_lbl", None)
            combo = getattr(banner_holder, "_banner_combo", None)
            if isinstance(lbl, QLabel):
                bpath = games.game_banner_cache_path(self._cache_dir, app_id, fallback=True)
                if bpath and os.path.isfile(bpath):
                    pix = QPixmap(bpath)
                    if not pix.isNull():
                        lbl.setPixmap(_rounded_pixmap(pix, 104, 34, 5.0))
                        lbl.setText("")
                    else:
                        lbl.clear()
                        lbl.setText("—")
                else:
                    lbl.clear()
                    lbl.setText("—")
            if isinstance(combo, QComboBox):
                combo.blockSignals(True)
                idx = combo.findData(banner_ov)
                combo.setCurrentIndex(max(0, idx))
                combo.blockSignals(False)

    def _apply_filter(self, text: str) -> None:
        needle = str(text or "").strip().casefold()
        for row, (app_id, name) in enumerate(self._games_rows):
            visible = not needle or needle in name.casefold() or needle in app_id
            self._table.setRowHidden(row, not visible)

    def _select_icon_tier(self, app_id: str, tier: str) -> None:
        set_game_asset_override(self._cache_dir, app_id, icon=tier)
        self._refresh_row(app_id)
        path = games.icon_path_for_quality(self._cache_dir, app_id, tier)
        if not os.path.isfile(path):
            self._start_fetch([(app_id, "icon", tier)])
        self._refresh_live_app_icons()

    def _on_banner_combo_picked(self, app_id: str, combo: QComboBox, idx: int) -> None:
        mode = str(combo.itemData(idx) or "auto")
        if mode == "custom":
            self._pick_custom_banner(app_id)
            return
        set_game_asset_override(self._cache_dir, app_id, banner=mode)
        self._refresh_row(app_id)
        if mode in ("low", "medium", "high"):
            bpath = games.banner_path_for_quality(self._cache_dir, app_id, mode)
            if not os.path.isfile(bpath):
                self._start_fetch([(app_id, "banner", mode)])

    def _pick_custom_icon(self, app_id: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Custom Game Icon",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.ico)",
        )
        if not path:
            return
        if import_custom_game_icon(self._cache_dir, app_id, path):
            self._refresh_row(app_id)
            self._refresh_live_app_icons()
            self._status.setText(f"Custom icon saved for AppID {app_id}.")

    def _pick_custom_banner(self, app_id: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Custom Game Banner",
            "",
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if path and import_custom_game_banner(self._cache_dir, app_id, path):
            self._status.setText(f"Custom banner saved for AppID {app_id}.")
        self._refresh_row(app_id)

    def _reset_game(self, app_id: str) -> None:
        set_game_asset_override(self._cache_dir, app_id, icon="auto", banner="auto")
        self._refresh_row(app_id)
        self._refresh_live_app_icons()

    def _reset_all(self) -> None:
        reset_all_game_asset_overrides(self._cache_dir)
        for app_id, _name in self._games_rows:
            self._refresh_row(app_id)
        self._refresh_live_app_icons()
        self._status.setText("All games reset to Auto.")

    def _fetch_missing_visible(self) -> None:
        jobs: list[tuple[str, str, str]] = []
        active_tier = library_image_quality().key
        for row, (app_id, _name) in enumerate(self._games_rows):
            if self._table.isRowHidden(row):
                continue
            for tier in _ICON_TIERS:
                if not os.path.isfile(games.icon_path_for_quality(self._cache_dir, app_id, tier)):
                    jobs.append((app_id, "icon", tier))
            if not os.path.isfile(
                games.banner_path_for_quality(self._cache_dir, app_id, active_tier)
            ):
                jobs.append((app_id, "banner", active_tier))
        if not jobs:
            self._status.setText("All visible previews are already cached.")
            return
        self._start_fetch(jobs)

    def _start_fetch(self, jobs: list[tuple[str, str, str]]) -> None:
        self._stop_worker()
        self._btn_fetch.setEnabled(False)
        worker = _BatchAssetFetchWorker(self._cache_dir, jobs, self)
        worker.game_updated.connect(self._on_worker_game_updated)
        worker.progress.connect(
            lambda done, total: self._status.setText(f"Fetching previews… {done}/{total}")
        )
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_worker_game_updated(self, app_id: str) -> None:
        self._refresh_row(app_id)
        self._refresh_live_app_icons()

    def _on_worker_finished(self) -> None:
        self._worker = None
        self._btn_fetch.setEnabled(True)
        self._status.setText("Preview fetch complete.")

    def _stop_worker(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.cancel()
            worker.wait(1500)
            self._worker = None

    def _refresh_live_app_icons(self) -> None:
        app = self._app
        if app is None:
            return
        for method in (
            "refresh_game_icon_shapes",
            "_refresh_grid_game_icon_shapes",
            "_refresh_queue_game_icon_shapes",
            "_refresh_header_game_icon_shapes",
        ):
            fn = getattr(app, method, None)
            if callable(fn):
                try:
                    fn()
                    if method == "refresh_game_icon_shapes":
                        break
                except Exception:
                    pass

    def reject(self) -> None:  # noqa: N802
        self._stop_worker()
        super().reject()

    def accept(self) -> None:  # noqa: N802
        self._stop_worker()
        super().accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_worker()
        super().closeEvent(event)
