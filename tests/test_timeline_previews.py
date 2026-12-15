"""Timeline hover cache, cancellation and isolated keyframe decoding."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication

from steempeg.core.preview_decoder import _PreviewProcess, _start_windowless, WIDTH, HEIGHT
from steempeg.infra import timeline_preview_cache as disk
from steempeg.ui.player.thumbnails import PreviewSniperWorker, _SNIPER_CACHE_MAX


def _report_console(connection):
    import ctypes

    with connection:
        connection.send((Path(sys.executable).name.lower(), ctypes.windll.kernel32.GetConsoleWindow()))


class TimelinePreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.worker = PreviewSniperWorker()
        self.worker.cache_dir = temp.name
        self.ready = threading.Event()
        self.worker.preview_ready.connect(lambda *_: self.ready.set(), Qt.DirectConnection)

    def tearDown(self):
        self.worker.kill_worker()
        self.assertTrue(self.worker.wait(3000))

    @unittest.skipUnless(sys.platform == "win32", "Windows preview subprocess")
    def test_preview_spawn_has_no_console_and_restores_interpreter(self):
        import multiprocessing
        from multiprocessing.spawn import get_executable

        original = get_executable()
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        with reader, writer:
            proc = ctx.Process(target=_report_console, args=(writer,), daemon=True)
            _start_windowless(proc)
            self.assertEqual(get_executable(), original)
            self.assertTrue(reader.poll(10))
            self.assertEqual(reader.recv(), ("pythonw.exe", 0))
            proc.join(5)
            self.assertEqual(proc.exitcode, 0)

    def test_batch_is_promoted_to_ram_without_writing_a_second_jpeg(self):
        image = QImage(WIDTH, HEIGHT, QImage.Format_RGB32)
        image.fill(Qt.red)
        self.assertTrue(image.save(str(self.folder / "thumb_0002.jpg")))
        worker = self.worker
        worker.request_frame("video.mp4", 3, batch_dir=str(self.folder))
        self.assertTrue(self.ready.wait(2))
        self.assertGreater(worker.cache[3].toImage().pixelColor(0, 0).red(), 240)
        self.assertIsNotNone(worker.request_frame("video.mp4", 3, batch_dir=str(self.folder)))
        self.assertFalse((self.folder / disk.SUBDIR).exists())

    def test_retarget_while_decoding_drops_previous_clip(self):
        started = threading.Event()
        release = threading.Event()
        requests = []
        pixmap = QPixmap(WIDTH, HEIGHT)
        pixmap.fill(Qt.blue)

        def decode(path, sec):
            requests.append((path, sec))
            if path == "old.mp4":
                started.set()
                release.wait(2)
            return pixmap, "pyav"

        worker = self.worker
        worker._decode_preview = decode
        worker.request_frame("old.mp4", 0)
        self.assertTrue(started.wait(2))
        worker.request_frame("old.mp4", 3)
        worker.request_frame("new.mp4", 6, duration_ms=7000)
        release.set()
        self.assertTrue(self.ready.wait(2))
        self.assertEqual(requests[:2], [("old.mp4", 0), ("new.mp4", 6)])
        self.assertNotIn(0, worker.cache)
        self.assertIn(6, worker.cache)
        self.assertFalse(Path(disk.preview_path(str(self.folder), "new.mp4", 0)).exists())

    def test_background_previews_stay_in_ram_and_respect_duration(self):
        worker = self.worker
        worker.duration_ms = 25_000
        worker._last_hover_bucket_sec = 18
        worker.pause_hover()
        self.assertEqual(worker._background_queue, [21, 15, 24, 12, 9, 6, 3])
        pixmap = QPixmap(WIDTH, HEIGHT)
        for sec in range(_SNIPER_CACHE_MAX + 3):
            worker._remember_cache(sec, pixmap)
        self.assertEqual(len(worker.cache), _SNIPER_CACHE_MAX)
        self.assertNotIn(0, worker.cache)

    def test_only_the_requested_frame_is_persisted(self):
        worker = self.worker
        pixels = QPixmap(WIDTH, HEIGHT)
        pixels.fill(Qt.red)
        warm = threading.Event()

        def decode(path, sec):
            if sec == 3:
                warm.set()
            return pixels, "pyav"

        worker._decode_preview = decode
        worker.request_frame("video.mp4", 0, duration_ms=5500)
        self.assertTrue(self.ready.wait(2))
        worker.pause_hover()
        self.assertTrue(warm.wait(2))
        self.assertEqual([p.name for p in self.folder.rglob("*.jpg")], ["s00000.jpg"])

    def test_disk_recency_is_not_written_on_every_read(self):
        image = QImage(WIDTH, HEIGHT, QImage.Format_RGB32)
        image.fill(Qt.blue)
        args = (str(self.folder), "video.mp4", 3)
        path = disk.save_preview_qimage(*args, image)
        with patch.object(disk.os, "utime") as touch:
            self.assertTrue(disk.load_preview_bytes(*args))
            touch.assert_not_called()
        old = time.time() - 172800
        os.utime(path, (old, old))
        self.assertTrue(disk.load_preview_bytes(*args))
        self.assertGreater(os.path.getmtime(path), old + 86400)

    def test_isolated_decoder_reuse_and_long_gop_fallback(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg required")
        path = str(self.folder / "long.mp4")
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=9",
            "-c:v", "libx264", "-g", "70", "-sc_threshold", "0", path,
        ], check=True, timeout=15)
        decoder = _PreviewProcess()
        self.addCleanup(decoder._stop)
        first = decoder.decode(path, None, 0, 3)
        self.assertEqual(len(first), WIDTH * HEIGHT * 3)
        pid = decoder._process.pid
        # The next keyframe at 7s must never be shown for the 3–6s interval.
        self.assertIsNone(decoder.decode(path, None, 3, 3))
        self.assertIsNone(decoder.decode("missing.mp4", None, 0, 3))
        last = decoder.decode(path, None, 6, 3)
        self.assertEqual(len(last), len(first))
        self.assertNotEqual(first, last)
        self.assertEqual(pid, decoder._process.pid)
        os.remove(path)  # No lingering media handle on Windows.
