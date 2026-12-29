"""Architecture contract tests and render bug regression tests."""
from __future__ import annotations

import ast
import builtins
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication, QTableWidget

from steempeg.render.bitrate import estimate_source_mb, plan_bitrate
from steempeg.render.output_formats import resolve_video_encoder
from steempeg.ui.render_thread import RenderThread, _bitrate_to_kbps

REPO = Path(__file__).resolve().parents[1]
BIN = REPO / "bin"
FFMPEG = BIN / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
FFPROBE = BIN / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


class ArchitectureContractTests(unittest.TestCase):
    def test_steempeg_app_mro_has_zero_overlapping_methods(self) -> None:
        from steempeg.app import SteempegApp

        seen: dict[str, list[str]] = {}
        for cls in SteempegApp.__mro__:
            if not cls.__module__.startswith("steempeg"):
                continue
            for name, obj in cls.__dict__.items():
                if name.startswith("__") and name.endswith("__"):
                    continue
                if callable(obj) or isinstance(obj, (staticmethod, classmethod, property)):
                    seen.setdefault(name, []).append(f"{cls.__module__}.{cls.__name__}")
        overlaps = {k: v for k, v in seen.items() if len(v) > 1}
        self.assertEqual(overlaps, {}, f"Unexpected MRO overlaps: {overlaps}")

    def test_legacy_public_imports_and_reexports_work(self) -> None:
        from steempeg.app import SteempegApp, _PLAYBACK_BUTTONS_QSS, main
        from steempeg.ui.library.controller import LibraryMixin, _CLIP_CURED_ROLE
        from steempeg.ui.library.rendered_library import (
            RENDERED_ALL_EXTS,
            RenderedLibraryMixin,
            match_screenshot_game_in_cache,
        )
        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget, TimelineCanvas
        from steempeg.ui.render_controller import RenderMixin
        from steempeg.ui.settings_dialog import (
            SettingsDialog,
            _SettingsWarmup,
            schedule_settings_warmup,
        )

        for obj in (
            SteempegApp,
            _PLAYBACK_BUTTONS_QSS,
            main,
            LibraryMixin,
            _CLIP_CURED_ROLE,
            RENDERED_ALL_EXTS,
            RenderedLibraryMixin,
            match_screenshot_game_in_cache,
            PlayerMixin,
            CustomTimelineWidget,
            TimelineCanvas,
            RenderMixin,
            SettingsDialog,
            _SettingsWarmup,
            schedule_settings_warmup,
        ):
            self.assertIsNotNone(obj)

    def test_decomposed_god_files_stay_under_2500_lines(self) -> None:
        for rel in (
            "steempeg/ui/render_controller.py",
            "steempeg/ui/library/controller.py",
            "steempeg/ui/library/rendered_library.py",
            "steempeg/ui/player/controller.py",
            "steempeg/app.py",
        ):
            count = len((REPO / rel).read_text(encoding="utf-8").splitlines())
            self.assertLess(count, 2500, f"{rel} grew back to {count} lines")

    def test_split_modules_have_no_top_level_facade_imports(self) -> None:
        family_facades = {
            "steempeg.app": (
                "steempeg/ui/shell_helpers.py",
                "steempeg/ui/shell_layout_and_density.py",
                "steempeg/ui/shell_library_builder.py",
                "steempeg/ui/shell_player_builder.py",
                "steempeg/ui/shell_theme_and_header.py",
            ),
            "steempeg.ui.render_controller": (
                "steempeg/ui/render_control/constants.py",
                "steempeg/ui/render_control/desktop_layout.py",
                "steempeg/ui/render_control/export_presets.py",
                "steempeg/ui/render_control/format_controls.py",
                "steempeg/ui/render_control/quality_and_target.py",
                "steempeg/ui/render_control/queue_ops.py",
                "steempeg/ui/render_control/status_chrome.py",
            ),
            "steempeg.ui.library.controller": (
                "steempeg/ui/library/clips_constants.py",
                "steempeg/ui/library/clips_filters_tags_notes.py",
                "steempeg/ui/library/clips_folders_and_watch.py",
                "steempeg/ui/library/clips_health_and_salvage.py",
                "steempeg/ui/library/clips_scan.py",
                "steempeg/ui/library/clips_selection_and_context.py",
                "steempeg/ui/library/clips_sort_and_icons.py",
                "steempeg/ui/library/clips_viewport.py",
            ),
            "steempeg.ui.library.rendered_library": (
                "steempeg/ui/library/rendered_constants.py",
                "steempeg/ui/library/library_tabs_router.py",
                "steempeg/ui/library/rendered_videos_controller.py",
                "steempeg/ui/library/screenshots_scan.py",
                "steempeg/ui/library/screenshots_view.py",
            ),
            "steempeg.ui.player.controller": (
                "steempeg/ui/player/clip_loading.py",
                "steempeg/ui/player/markers_screenshots_quality.py",
                "steempeg/ui/player/playback_surface.py",
                "steempeg/ui/player/trim_and_seek.py",
            ),
            "steempeg.ui.settings_dialog": (
                "steempeg/ui/settings_constants.py",
                "steempeg/ui/settings_pane_layout.py",
                "steempeg/ui/settings_persist.py",
                "steempeg/ui/settings_previews.py",
                "steempeg/ui/settings_warmup.py",
            ),
            "steempeg.ui.player.controls.timeline": (
                "steempeg/ui/player/controls/timeline_widgets.py",
            ),
        }
        violations: list[str] = []
        for facade, split_modules in family_facades.items():
            for rel in split_modules:
                tree = ast.parse((REPO / rel).read_text(encoding="utf-8"), filename=rel)
                for node in tree.body:
                    if isinstance(node, ast.ImportFrom) and node.module == facade:
                        violations.append(f"{rel}:{node.lineno} from {node.module} import ...")
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name == facade:
                                violations.append(f"{rel}:{node.lineno} import {alias.name}")
        self.assertEqual(violations, [], f"Top-level parent facade imports found: {violations}")

    def test_app_py_loads_as_main_without_circular_import(self) -> None:
        app_path = REPO / "steempeg" / "app.py"
        code = (
            "import pathlib, sys; "
            f"p = pathlib.Path({str(app_path)!r}); "
            "src = p.read_text(encoding='utf-8'); "
            "marker = 'if __name__ == \"__main__\":\\n    main()'; "
            "assert marker in src; "
            "trimmed = src.replace(marker, 'pass', 1); "
            "ns = {'__name__': '__main__', '__file__': str(p)}; "
            "exec(compile(trimmed, str(p), 'exec'), ns); "
            "assert 'SteempegApp' in ns"
        )
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"app.py failed to load as __main__:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_no_undefined_names_across_steempeg(self) -> None:
        builtin_names = set(dir(builtins)) | {
            "__file__",
            "__name__",
            "__doc__",
            "__package__",
            "__spec__",
            "__builtins__",
            "__cached__",
            "__loader__",
            "__annotations__",
            "__class__",
        }

        def _is_type_checking(node: ast.AST) -> bool:
            if isinstance(node, ast.If):
                t = node.test
                if isinstance(t, ast.Name) and t.id == "TYPE_CHECKING":
                    return True
                if isinstance(t, ast.Attribute) and t.attr == "TYPE_CHECKING":
                    return True
            return False

        class _ScopeChecker(ast.NodeVisitor):
            def __init__(self) -> None:
                self.scopes: list[set[str]] = [set(builtin_names)]
                self.undefined: list[tuple[int, str]] = []

            def _push(self, names: set[str] | None = None) -> None:
                self.scopes.append(set(names) if names else set())

            def _pop(self) -> None:
                self.scopes.pop()

            def _is_defined(self, name: str) -> bool:
                return any(name in s for s in reversed(self.scopes))

            def _collect_targets(self, target: ast.AST, out: set[str]) -> None:
                if isinstance(target, ast.Name):
                    out.add(target.id)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for elt in target.elts:
                        self._collect_targets(elt, out)
                elif isinstance(target, ast.Starred):
                    self._collect_targets(target.value, out)

            def _collect_block_defs(self, stmts: list[ast.stmt]) -> set[str]:
                names: set[str] = set()
                outer = self

                class _Collector(ast.NodeVisitor):
                    def visit_If(self, n: ast.If) -> None:
                        if _is_type_checking(n):
                            for s in n.orelse:
                                self.visit(s)
                            return
                        self.generic_visit(n)

                    def visit_FunctionDef(self, n: ast.FunctionDef) -> None:
                        names.add(n.name)

                    def visit_AsyncFunctionDef(self, n: ast.AsyncFunctionDef) -> None:
                        names.add(n.name)

                    def visit_ClassDef(self, n: ast.ClassDef) -> None:
                        names.add(n.name)

                    def visit_Import(self, n: ast.Import) -> None:
                        for alias in n.names:
                            names.add(alias.asname or alias.name.split(".")[0])

                    def visit_ImportFrom(self, n: ast.ImportFrom) -> None:
                        for alias in n.names:
                            names.add("*" if alias.name == "*" else (alias.asname or alias.name))

                    def visit_Assign(self, n: ast.Assign) -> None:
                        for tgt in n.targets:
                            outer._collect_targets(tgt, names)

                    def visit_AnnAssign(self, n: ast.AnnAssign) -> None:
                        outer._collect_targets(n.target, names)

                    def visit_AugAssign(self, n: ast.AugAssign) -> None:
                        outer._collect_targets(n.target, names)

                    def visit_For(self, n: ast.For) -> None:
                        outer._collect_targets(n.target, names)
                        for s in n.body + n.orelse:
                            self.visit(s)

                    def visit_AsyncFor(self, n: ast.AsyncFor) -> None:
                        outer._collect_targets(n.target, names)
                        for s in n.body + n.orelse:
                            self.visit(s)

                    def visit_With(self, n: ast.With) -> None:
                        for item in n.items:
                            if item.optional_vars:
                                outer._collect_targets(item.optional_vars, names)
                        for s in n.body:
                            self.visit(s)

                    def visit_AsyncWith(self, n: ast.AsyncWith) -> None:
                        for item in n.items:
                            if item.optional_vars:
                                outer._collect_targets(item.optional_vars, names)
                        for s in n.body:
                            self.visit(s)

                    def visit_ExceptHandler(self, n: ast.ExceptHandler) -> None:
                        if n.name:
                            names.add(n.name)
                        for s in n.body:
                            self.visit(s)

                    def visit_NamedExpr(self, n: ast.NamedExpr) -> None:
                        outer._collect_targets(n.target, names)
                        self.visit(n.value)

                    def visit_Global(self, n: ast.Global) -> None:
                        names.update(n.names)

                    def visit_Nonlocal(self, n: ast.Nonlocal) -> None:
                        names.update(n.names)

                    def visit_Lambda(self, n: ast.Lambda) -> None:
                        return

                    def visit_ListComp(self, n: ast.ListComp) -> None:
                        return

                    def visit_SetComp(self, n: ast.SetComp) -> None:
                        return

                    def visit_DictComp(self, n: ast.DictComp) -> None:
                        return

                    def visit_GeneratorExp(self, n: ast.GeneratorExp) -> None:
                        return

                collector = _Collector()
                for stmt in stmts:
                    collector.visit(stmt)
                return names

            def visit_Module(self, node: ast.Module) -> None:
                defs = self._collect_block_defs(node.body)
                if "*" in defs:
                    return
                self.scopes[0].update(defs)
                for stmt in node.body:
                    if not _is_type_checking(stmt):
                        self.visit(stmt)

            def visit_If(self, node: ast.If) -> None:
                if _is_type_checking(node):
                    for stmt in node.orelse:
                        self.visit(stmt)
                    return
                self.generic_visit(node)

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                for dec in node.decorator_list:
                    self.visit(dec)
                for base in node.bases:
                    self.visit(base)
                for kw in node.keywords:
                    self.visit(kw.value)
                self._push(self._collect_block_defs(node.body))
                for stmt in node.body:
                    self.visit(stmt)
                self._pop()

            def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
                for dec in node.decorator_list:
                    self.visit(dec)
                defaults = list(node.args.defaults) + [
                    d for d in node.args.kw_defaults if d is not None
                ]
                for default in defaults:
                    self.visit(default)
                params = {
                    a.arg
                    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                }
                if node.args.vararg:
                    params.add(node.args.vararg.arg)
                if node.args.kwarg:
                    params.add(node.args.kwarg.arg)
                defs = self._collect_block_defs(node.body)
                if "*" in defs:
                    return
                self._push(params | defs)
                for stmt in node.body:
                    self.visit(stmt)
                self._pop()

            visit_FunctionDef = _visit_func
            visit_AsyncFunctionDef = _visit_func

            def visit_Lambda(self, node: ast.Lambda) -> None:
                defaults = list(node.args.defaults) + [
                    d for d in node.args.kw_defaults if d is not None
                ]
                for default in defaults:
                    self.visit(default)
                params = {
                    a.arg
                    for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                }
                if node.args.vararg:
                    params.add(node.args.vararg.arg)
                if node.args.kwarg:
                    params.add(node.args.kwarg.arg)
                self._push(params)
                self.visit(node.body)
                self._pop()

            def _visit_comp(self, node: ast.AST, elt_nodes: list[ast.AST]) -> None:
                self._push()
                for gen in node.generators:
                    self.visit(gen.iter)
                    targets: set[str] = set()
                    self._collect_targets(gen.target, targets)
                    self.scopes[-1].update(targets)
                    for cond in gen.ifs:
                        self.visit(cond)
                for elt in elt_nodes:
                    self.visit(elt)
                self._pop()

            def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                self.visit(node.value)
                target = node.target
                if isinstance(target, ast.Name):
                    # Walrus targets bind in the nearest non-comprehension scope
                    # (and are visible immediately inside the current comprehension).
                    self.scopes[-1].add(target.id)

            def visit_ListComp(self, n: ast.ListComp) -> None:
                self._visit_comp(n, [n.elt])

            def visit_SetComp(self, n: ast.SetComp) -> None:
                self._visit_comp(n, [n.elt])

            def visit_GeneratorExp(self, n: ast.GeneratorExp) -> None:
                self._visit_comp(n, [n.elt])

            def visit_DictComp(self, n: ast.DictComp) -> None:
                self._visit_comp(n, [n.key, n.value])

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                if node.value:
                    self.visit(node.value)

            def visit_Name(self, node: ast.Name) -> None:
                if isinstance(node.ctx, ast.Load) and not self._is_defined(node.id):
                    self.undefined.append((node.lineno, node.id))

        found: list[str] = []
        for py_file in sorted((REPO / "steempeg").rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            checker = _ScopeChecker()
            checker.visit(tree)
            for lineno, name in checker.undefined:
                rel = py_file.relative_to(REPO).as_posix()
                found.append(f"{rel}:{lineno}: {name}")
        self.assertEqual(found, [], f"Undefined names found:\n" + "\n".join(found))

    def test_fill_screenshots_table_row_does_not_raise_name_error(self) -> None:
        _qapp()
        from steempeg.ui.library.rendered_library import RenderedLibraryMixin

        class _Host(RenderedLibraryMixin):
            def _screenshot_app_id_for_game_label(self, label, *, app_id="", source=""):
                return ""

        with tempfile.TemporaryDirectory() as td:
            shot = Path(td) / "shot.png"
            shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            host = _Host()
            host.table_screenshots = QTableWidget(1, 4)
            host._fill_screenshots_table_row(
                0,
                path=str(shot),
                game="WuWa",
                source="steam",
                mtime=shot.stat().st_mtime,
            )
            self.assertIn("WuWa", host.table_screenshots.item(0, 0).text())
            self.assertTrue(bool(host.table_screenshots.item(0, 3).text().strip()))


class RenderPureLogicRegressionTests(unittest.TestCase):
    def test_bitrate_to_kbps_parses_k_m_and_numeric_values(self) -> None:
        self.assertEqual(_bitrate_to_kbps("1500k"), 1500)
        self.assertEqual(_bitrate_to_kbps("1500.5k"), 1500)
        self.assertEqual(_bitrate_to_kbps("1M"), 1000)
        self.assertEqual(_bitrate_to_kbps("2.5M"), 2500)
        self.assertEqual(_bitrate_to_kbps("800"), 800)
        self.assertEqual(_bitrate_to_kbps("50k"), 100)
        self.assertEqual(_bitrate_to_kbps("", default=1234), 1234)
        self.assertEqual(_bitrate_to_kbps("invalid", default=1234), 1234)

    def test_estimate_source_mb_and_audio_floor_warning(self) -> None:
        src_mb_no_audio = estimate_source_mb(60.0, 10.0, 0)
        src_mb_wav = estimate_source_mb(60.0, 10.0, 1411)
        self.assertGreater(src_mb_wav, src_mb_no_audio)

        # Lossless mode with WAV audio keeps source video bitrate (within 1 MiB rounding).
        lossless = plan_bitrate(
            60.0, 10.0, 1, 1411, 60, is_lossless=True, native_height=1080
        )
        self.assertIsNotNone(lossless)
        self.assertAlmostEqual(lossless.video_kbps, 10000, delta=150)

        # Tiny custom target smaller than WAV audio floor appends warning.
        tiny = plan_bitrate(
            60.0, 10.0, 2, 1411, 60, is_custom=True, native_height=1080
        )
        self.assertIsNotNone(tiny)
        self.assertIn("Audio needs", tiny.label)
        self.assertEqual(tiny.color, "#ff8800")

    def test_webm_av1_falls_back_to_vp9_without_svtav1(self) -> None:
        with mock.patch("steempeg.core.capabilities.hardware_av1_encoder", return_value=None):
            self.assertEqual(
                resolve_video_encoder("AV1", "libx264", available_av1=False, container="WebM"),
                "libvpx-vp9",
            )
            self.assertEqual(
                resolve_video_encoder("AV1", "libx264", available_av1=False, container="MP4"),
                "libx264",
            )


@unittest.skipUnless(FFMPEG.is_file() and FFPROBE.is_file(), "bundled FFmpeg is unavailable")
class RenderMatrixRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _qapp()

    def _make_source(self, folder: str) -> Path:
        src = Path(folder) / "src_60fps.mp4"
        subprocess.run(
            [
                str(FFMPEG), "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                "-t", "3", "-c:v", "libx264", "-b:v", "2000k",
                "-c:a", "aac", "-b:a", "128k", "-y", str(src),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        return src

    def _probe_frames(self, path: Path) -> tuple[dict, str]:
        p = subprocess.run(
            [
                str(FFPROBE), "-v", "error", "-count_frames",
                "-show_entries", "stream=codec_type,codec_name,avg_frame_rate,nb_read_frames,duration",
                "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        dec = subprocess.run(
            [str(FFMPEG), "-v", "error", "-i", str(path), "-f", "null", "-"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return json.loads(p.stdout), dec.stderr.strip()

    def _run_render(self, src: Path, folder: str, quality: str, fname: str, enc: str, vb: str,
                    fps: str, afmt: str, ab: str, **kw) -> tuple[bool, str, Path]:
        outp = Path(folder) / fname
        res: list[tuple[bool, str]] = []
        worker = RenderThread(
            [str(src)], quality, str(outp), str(FFMPEG), folder, enc, vb, fps,
            False, False, afmt, ab, **kw
        )
        worker.finished_signal.connect(lambda ok, err, _p: res.append((ok, err)))
        worker.run()
        ok, err = res[0] if res else (False, "NO SIGNAL")
        return ok, err, outp

    def test_direct_copy_with_30fps_mkv_reencodes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = self._make_source(td)
            ok, err, outp = self._run_render(
                src, td, "Direct Copy (Lossless, 180p)", "dc_30.mkv",
                "libx264", "1500k", "30 FPS", "Copy", "128k",
            )
            self.assertTrue(ok, err)
            info, dec_err = self._probe_frames(outp)
            vs = [s for s in info["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual(vs["avg_frame_rate"], "30/1")
            frames = int(vs["nb_read_frames"])
            self.assertTrue(85 <= frames <= 96, f"Expected ~90 frames, got {frames}")
            self.assertEqual(dec_err, "", f"Unexpected decode errors: {dec_err}")

            # Trimmed Direct Copy + 30 FPS -> MKV
            ok2, err2, outp2 = self._run_render(
                src, td, "Direct Copy (Lossless, 180p)", "dc_30_trim.mkv",
                "libx264", "1500k", "30 FPS", "Copy", "128k",
                trim_start_sec=0.5, trim_duration_sec=1.5,
            )
            self.assertTrue(ok2, err2)
            info2, dec_err2 = self._probe_frames(outp2)
            vs2 = [s for s in info2["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual(vs2["avg_frame_rate"], "30/1")
            self.assertEqual(dec_err2, "")

    def test_mkv_30fps_reencode_and_target_size_M_suffix_and_twopass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = self._make_source(td)
            cases = [
                ("180p (Custom)", "r_h264_aac.mkv", "libx264", "1000k", "AAC", {}),
                ("Original (Re-encoded, 180p)", "r_h265_flac.mkv", "libx265", "1000k", "FLAC", {}),
                ("180p (Custom)", "r_mt.mkv", "libx264", "1000k", "FLAC", {"trim_ranges": [(0.3, 1.1), (1.6, 2.4)]}),
                ("🎯 Target File Size...", "t_1m.mp4", "libx264", "1M", "AAC", {"two_pass": False}),
                ("🎯 Target File Size...", "t_2p_x264.mkv", "libx264", "500k", "AAC", {"two_pass": True}),
                ("🎯 Target File Size...", "t_2p_x265.mkv", "libx265", "500k", "AAC", {"two_pass": True}),
            ]
            for quality, fname, enc, vb, afmt, kw in cases:
                with self.subTest(fname=fname):
                    ok, err, outp = self._run_render(
                        src, td, quality, fname, enc, vb, "30 FPS", afmt, "128k", **kw
                    )
                    self.assertTrue(ok, err)
                    info, dec_err = self._probe_frames(outp)
                    vs = [s for s in info["streams"] if s["codec_type"] == "video"][0]
                    self.assertEqual(vs["avg_frame_rate"], "30/1")
                    self.assertEqual(dec_err, "")
