"""Filenames under assets/ bundled into frozen (PyInstaller) builds.

Single source of truth for the compiler script and release checks.
Health-tier icons are merged from HEALTH_ICON_FILES so new tiers (e.g. cured.png)
cannot be forgotten in the build manifest.
"""
from __future__ import annotations

from steempeg.core.dash.health import HEALTH_ICON_FILES, WARNING_ICON_FILE

_BASE_ASSETS = (
    "logo.png",
    "logo.ico",
    "logo_pro.png",
    "logo_pro.ico",
    "github.jpg",
    "applejuicy23.png",
    "kofi.png",
    "steam.png",
    "ffmpeg.png",
    "pyav.png",
    "mpv.png",
    "icon_play.png",
    "icon_play_aligned.png",
    "icon_pause.png",
    "playmini.png",
    "less15.png",
    "more15.png",
    "icon_play_pro.png",
    "icon_pause_pro.png",
    "less15_pro.png",
    "more15_pro.png",
    "unknown_icon.png",
    "copyfile.png",
    "theatremode.png",
    "theatremodeclosed.png",
    "trim_icon.png",
    "cancel.png",
    "linevolume.png",
    "btn_fullscreen.png",
    "btn_exit_fullscreen.png",
    # Player-header plaques — Completed / Rendering (static cube) glyphs.
    "completed.png",
    "rendering.png",
    "kill.png",
    "knife.png",
    "nine.png",
    "one.png",
    "point.png",
    "restrict.png",
    "screenshot.png",
    "seven.png",
    "six.png",
    "smoke.png",
    "tazer.png",
    "three.png",
    "two.png",
    "zero.png",
    "bomb.png",
    "buttonvolume.png",
    "death.png",
    "defuse.png",
    "eight.png",
    "explosion.png",
    "firemolotov.png",
    "five.png",
    "flashbang.png",
    "four.png",
    "grenade.png",
    "scrollerhead2.png",
    "scrollerbody.png",
    "scrolleback.png",
    "saderror.png",
    "saderror2.png",
    "hideeye.png",
    "showeye.png",
    "multiplier.png",
    "dot.png",
    "clipcut1.png",
    "clipcut2.png",
    "pointuser.png",
    "markersettings.png",
    "clipcutback.png",
    "filter.png",
    "durationsort1.png",
    "durationsort2.png",
    "datesort1.png",
    "datesort2.png",
    "lettersort1.png",
    "lettersort2.png",
    "defaultsort.png",
    "camera.png",
    "buttonvolume1.png",
    "buttonvolume2.png",
    "buttonvolume3.png",
    "volumeoff.png",
    "health.png",
    "nohealth.png",
    "chupisuccess.png",
    "bughunter_chupi.png",
    "bullhorn_chupi.png",
    "typetypetech_chupi.png",
    "chupiwarn.png",
    "chupicutewarn.png",
    "history.png",
    "clear.png",
    "info.png",
    "playinfo2.png",
    "arrow.png",
    "arrow_drop.png",
    "arrow_right.png",
    "settings.png",
    "settings2.png",
    "desktop.png",
    "portable.png",
    "addclip.png",
    "queue.png",
    "startrender.png",
    "pauserender.png",
    "cancelrender.png",
    # Leave / Resume queue-mode CTAs (desktop dash + portable strip).
    "exit.png",
    "resume.png",
    "logsinfo.png",
    # About / easter-egg logo variant.
    "phibechipeegg.png",
    "play2.png",
    "loupe.png",
    "pause_player.png",
    "windows.png",
    "linux.png",
    "steamdeck.png",
    "bazzitelogo.svg",
    "update.png",
    "dev.png",
    "sourceinfo.png",
    "videosettings.png",
    "audiosettings.png",
    "exportsettings.png",
    "presetsettings.png",
    # Settings rail glyphs (Lucide outline icons).
    "settings_tab_general.svg",
    "settings_tab_visual.svg",
    "settings_tab_notifications.svg",
    "title_whats_new.svg",
    "title_help.svg",
    "settings_tab_performance.svg",
    "settings_tab_support.svg",
    "settings_tab_pro.svg",
    "settings_tab_advanced.svg",
)

_HEALTH_ASSETS = tuple(sorted({*HEALTH_ICON_FILES.values(), WARNING_ICON_FILE}))

# Library Size picker glyphs (must match CARD_SIZE_GRID_ASSETS in icon_assets).
_SIZE_GRID_ASSETS = (
    "grid_high.png",
    "grid_mid.png",
    "grid_low.png",
)

BUNDLED_ASSET_FILES: tuple[str, ...] = (
    _BASE_ASSETS + _HEALTH_ASSETS + _SIZE_GRID_ASSETS
)

# Per-game DASH init donors live under assets/donors/<app_id>/ (not flat filenames).
# PyInstaller adds the whole tree via ``BUNDLED_DONOR_TREE``; Linux packs copy assets/.
BUNDLED_DONOR_TREE = "donors"

# Nested font folders (OFL) — not in the flat PNG list; freeze must Tree-copy them.
BUNDLED_FONT_TREES: tuple[str, ...] = (
    "fonts/fredoka",
    "fonts/selawik",
)
