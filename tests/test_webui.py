"""Loopback only. Exercise real HTTP and task hand-off with no connected game."""

import json
import logging
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from src.gui.webui_settings import WebSettings, WebUI
from src.image.frame_processes import uid_rect
from src.interaction.cloud_game import CloudCapture
from src.route.base_scheduler import RoutePause
from src.route.shiny_alert import ShinyAlert
from src.tasks.onetime.super_queue_task import SuperQueueTask
from src.webui.monitor import Monitor
from src.webui.server import Dashboard, Server, password_hash


def executor():
    ex = Mock(current_job=None, exclusive_owner=None, pause_start=None, paused=False, exit_event=threading.Event())
    ex.device_manager.cloud_selected = True
    ex.device_manager.capture_method.connected.return_value = True
    ex.get_frame_snapshot.return_value = None
    task = SuperQueueTask(ex, SimpleNamespace(tr=str))
    task.running = task._enabled = True
    task.start_time = int(time.time())
    ex.current_task = task
    ex.onetime_tasks = [task]
    ex.is_executor_thread.return_value = False

    def pause(target=None):
        if target is None:
            ex.pause_start = time.time()
            ex.paused = True

    ex.pause.side_effect = pause
    ex.start.side_effect = lambda: setattr(ex, "paused", False)
    return ex


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.ex = executor()
        self.task = self.ex.current_task
        self.monitor = Monitor(self.ex, str)
        self.addCleanup(self.monitor.close)

    def test_snapshot_copied_and_uid_masked_without_capture(self):
        frame = np.full((720, 1280, 3), 255, np.uint8)
        self.ex.get_frame_snapshot.return_value = (frame.copy(), time.time())
        preview = self.monitor.frame()
        assert preview is not None
        image = cv2.imdecode(np.frombuffer(preview[1], np.uint8), 1)
        assert image is not None
        x, y, w, h = uid_rect(1280, 720)
        self.assertLess(int(image[y : y + h, x : x + w].mean()), 5)
        self.assertEqual(int(frame.min()), 255)
        self.ex.device_manager.capture_method.get_frame.assert_not_called()
        self.ex.device_manager.capture_method = Mock()
        self.assertIsNone(self.monitor.frame())
        self.ex.device_manager.capture_method.connected.return_value = False
        self.assertEqual(self.monitor.status()["device"], "cloud_offline")

    def test_only_task_logs_and_progress_are_shared(self):
        self.task.info = {"当前成员": "route", "轮次": 7, "途径点": "3/4", "private": "do not share"}
        for text in ("moving", "password=hidden", "https://example.org", "uid=123"):
            record = logging.LogRecord("ok", logging.INFO, "", 0, text, (), None)
            record.threadName = "TaskExecutor"
            self.monitor.log.handle(record)
        data = self.monitor.status()
        self.assertEqual(data["cycle"], "7")
        self.assertEqual(data["point"], "3/4")
        self.assertNotIn("private", data)
        self.assertEqual([line[2] for line in data["logs"]], ["moving"])

    def test_cloud_phase_is_read_only_and_old_frames_are_withheld(self):
        capture = Mock(spec=CloudCapture, session=object())
        self.ex.device_manager.capture_method = capture
        with patch("src.webui.monitor._page", return_value="queue") as read:
            self.monitor.status()
            probe = self.monitor.probe
            assert probe is not None
            probe.join(2)
            self.assertEqual(self.monitor.status()["phase"], "queue")
            self.assertIsNone(self.monitor.frame())
            read.assert_called_once_with(capture.session)
        self.ex.get_frame_snapshot.assert_not_called()
        capture.connected.return_value = False
        self.assertEqual(self.monitor.status()["phase"], "")

    def test_ordinary_pause_resume_and_stale_commands(self):
        revision = self.monitor.status()["revision"]
        self.assertTrue(self.monitor.act("pause", revision))
        self.assertTrue(self.task.paused)
        self.assertFalse(self.monitor.act("resume", revision))
        current = self.monitor.status()["revision"]
        self.assertTrue(self.monitor.act("resume", current))
        self.assertFalse(self.task.paused)
        self.assertFalse(self.monitor.act("pause", revision))
        revision = self.monitor.status()["revision"]
        self.task.start_time += 1
        self.assertFalse(self.monitor.act("pause", revision))
        self.ex.pause()
        locked = self.monitor.status()
        self.assertEqual(locked["state"], "locked")
        self.assertFalse(self.monitor.act("resume", locked["revision"]))

    def test_review_authorizes_only_this_alert_and_reenters_route(self):
        route = object()
        alert = ShinyAlert("found", None, notification_frame=None)
        self.task._prepare_member = Mock()
        self.task.run_route = Mock(side_effect=[alert, None, alert, None])
        last = ""
        with ThreadPoolExecutor(1) as pool:
            for action in ("false_alarm", "caught"):
                self.ex.pause()
                job = pool.submit(self.task._play_route, route)
                try:
                    for _ in range(100):
                        data = self.monitor.status()
                        if data["state"] == "review":
                            break
                        time.sleep(0.01)
                    self.assertEqual(data["state"], "review")
                    self.assertFalse(self.monitor.act("resume", data["revision"]))
                    self.assertFalse(self.monitor.act(action, last))
                    self.assertTrue(self.monitor.act(action, data["revision"]))
                    self.assertFalse(self.monitor.act(action, data["revision"]))
                    last = data["revision"]
                    job.result(2)
                finally:
                    if not job.done():
                        self.monitor.close()
        self.assertEqual(self.task._prepare_member.call_count, 2)
        self.assertEqual(self.task.run_route.call_count, 4)

    def test_review_respects_skip_from_desktop(self):
        self.task.queue_context = Mock(run=Mock(id="current"))
        self.task.run_route = Mock(side_effect=[ShinyAlert("found", None, notification_frame=None), None])
        self.task._prepare_member = Mock()

        def review(task, alert):
            task.skip_id = "current"
            return True

        self.ex.review_shiny = review
        self.task._play_route(object())
        self.task.run_route.assert_called_once()
        self.task._prepare_member.assert_not_called()

    def test_close_does_not_resume_and_unrelated_pauses_propagate(self):
        self.task.run_route = Mock(side_effect=RoutePause("manual", None))
        with self.assertRaises(RoutePause):
            self.task._play_route(object())
        self.task.run_route = Mock(side_effect=ShinyAlert("found", None, notification_frame=None))
        self.ex.pause()
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.task._play_route, object())
            self.monitor.close()
            with self.assertRaises(ShinyAlert):
                job.result(2)
        with self.assertRaises(ShinyAlert):
            self.task._play_route(object())
        self.ex.start.assert_not_called()

    def test_review_cannot_authorize_a_different_pause(self):
        self.ex.pause()
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.monitor.review_shiny, self.task, ShinyAlert("found", None, notification_frame=None))
            try:
                for _ in range(100):
                    data = self.monitor.status()
                    if data["state"] == "review":
                        break
                    time.sleep(0.01)
                self.assertEqual(data["state"], "review")
                self.ex.pause_start += 1
                self.assertFalse(self.monitor.act("caught", data["revision"]))
                self.assertFalse(job.result(2))
            finally:
                self.monitor.close()
        self.ex.start.assert_not_called()


class WebAPITest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("src.route.shiny_alert.HISTORY", self.root))
        self.monitor = Monitor(executor(), str)
        self.addCleanup(self.monitor.close)
        self.api = Dashboard(self.monitor, password_hash("test-local-only"), {})
        self.server = Server(self.api.app, False, 0)
        self.addCleanup(self.server.close)
        self.address = self.server.socket.getsockname()
        self.assertEqual(self.address[0], "127.0.0.1")
        for _ in range(100):
            if self.server.server.started:
                break
            time.sleep(0.02)
        self.assertTrue(self.server.server.started)
        self.headers = {}

    def request(self, path, data=None, **extra):
        conn = HTTPConnection(*self.address, timeout=4)
        try:
            headers = {"Content-Type": "application/json", **self.headers, **extra}
            conn.request(
                "POST" if data is not None else "GET", path, json.dumps(data) if data is not None else None, headers
            )
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def login(self):
        status, body = self.request("/api/login", {"password": "test-local-only"})
        self.assertEqual(status, 200)
        self.headers["Authorization"] = "Bearer " + json.loads(body)["token"]

    def test_protected_routes_control_and_logout(self):
        self.assertEqual(self.request("/")[0], 200)
        for name in ("status", "frame", "history/image.png", "thumb/image.png"):
            self.assertEqual(self.request("/api/" + name)[0], 401)
        self.assertEqual(self.request("/api/action", {})[0], 401)
        self.assertEqual(self.request("/api/login", {"password": "incorrect"})[0], 401)
        self.login()
        data = json.loads(self.request("/api/status")[1])
        action = {"action": "pause", "revision": data["revision"]}
        self.assertEqual(self.request("/api/action", action, Origin="http://example.com")[0], 403)
        self.assertEqual(self.request("/api/action", action)[0], 204)
        self.assertEqual(self.request("/api/action", action)[0], 409)
        self.assertEqual(self.request("/api/frame")[0], 204)
        self.assertEqual(self.request("/api/logout", {})[0], 204)
        self.assertEqual(self.request("/api/status")[0], 401)

    def test_history_limits_access_and_guest_throttling(self):
        name = "shiny-20261220-161050-200000.png"
        image = cv2.imencode(".png", np.zeros((360, 640, 3), np.uint8))[1].tobytes()
        (self.root / name).write_bytes(image)
        (self.root / "unrelated.png").write_bytes(b"private")
        self.login()
        self.assertEqual(self.request("/api/history/" + name), (200, image))
        thumb = cv2.imdecode(np.frombuffer(self.request("/api/thumb/" + name)[1], np.uint8), 1)
        assert thumb is not None
        self.assertEqual(thumb.shape, (225, 400, 3))
        self.assertEqual(self.request("/api/history/unrelated.png")[0], 404)
        self.assertEqual(self.request("/api/history/..%2funrelated.png")[0], 404)
        self.api.attempts.extend([time.monotonic()] * 8)
        self.assertEqual(self.request("/api/login", {"password": "test-local-only"})[0], 429)


class WebSettingsTest(unittest.TestCase):
    def test_off_by_default_salted_password_and_restart(self):
        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        self.assertIsNotNone(app)
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "webui.json"
        self.enterContext(chdir(path.parent))  # No i18n_src directory in a release.
        self.enterContext(patch("src.gui.webui_settings.WEBUI_FILE", path))
        server = self.enterContext(patch("src.webui.server.Server"))
        ex = executor()
        tr = Mock(side_effect=str)
        ui = WebUI(ex, tr)
        self.addCleanup(ui.close)
        form = WebSettings(ui)
        self.addCleanup(form.deleteLater)
        self.assertFalse(form.enabled.isChecked())
        self.assertFalse(form.lan.isChecked())
        form.enabled.setChecked(True)
        form.save()
        self.assertFalse(path.exists())
        server.assert_not_called()
        ex.enable_frame_snapshots.assert_not_called()
        form.port.setValue(8844)
        form.password.setText("test-local-only")
        form.save()
        self.assertNotIn("test-local-only", path.read_text())
        for label in ("连接面板", "运行中", "关闭", "误报，继续"):
            tr.assert_any_call(label)
        self.assertEqual(server.call_args.args[1:], (False, 8844))
        ui.close()
        restored = WebUI(ex, str)
        self.addCleanup(restored.close)
        self.assertEqual(restored.options, ui.options)
        self.assertEqual(restored.apply(False, False, 8844, ""), "")
        self.assertIsNone(restored.server)
        path.write_text('{"enabled":"false","lan":true}')
        self.assertFalse(WebUI(ex, str).options.enabled)
