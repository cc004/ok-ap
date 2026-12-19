import threading
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cloud.launcher import WindowChoiceApp, WindowDevices
from src.core.daily_exit import ENABLED, HOUR, MINUTE, daily_exit_options, terminate_local_game, wait_for_daily_exit


class DailyExitTests(unittest.TestCase):
    def reaches_cutoff(self, settings, *times):
        event = Mock()
        event.wait.side_effect = [False] * (len(times) - 1) + [True]
        with patch("src.core.daily_exit.datetime") as clock:
            clock.now.side_effect = [datetime.fromisoformat(t) for t in times]
            return wait_for_daily_exit(settings, event)

    def test_opt_in_and_minute_boundary(self):
        settings = daily_exit_options.default_config.copy()
        times = ("2026-01-01 03:54:59", "2026-01-01 03:55:00")
        self.assertFalse(self.reaches_cutoff(settings, *times))
        settings[ENABLED] = True
        self.assertTrue(self.reaches_cutoff(settings, *times))
        self.assertFalse(self.reaches_cutoff(settings, "2026-01-01 03:55:01", "2026-01-01 03:55:40"))
        self.assertFalse(self.reaches_cutoff(settings, "2026-01-01 03:54:59", "2026-01-01 03:56:00"))

    def test_midnight_and_live_changes(self):
        settings = {ENABLED: True, HOUR: 0, MINUTE: 0}
        self.assertTrue(self.reaches_cutoff(settings, "2026-01-01 23:59:59", "2026-01-02 00:00:00"))
        event = Mock()

        def disable(_):
            if not settings[ENABLED]:
                return True
            settings[ENABLED] = False
            return False

        event.wait.side_effect = disable
        with patch("src.core.daily_exit.datetime") as clock:
            clock.now.side_effect = [datetime(2026, 1, 1, 23, 59, 59), datetime(2026, 1, 2)]
            self.assertFalse(wait_for_daily_exit(settings, event))

    def test_paused_cloud_tasks_stop_before_private_window_closes(self):
        manager = WindowDevices.__new__(WindowDevices)
        manager._switch = threading.RLock()
        manager.config = Mock()
        manager.config.get.return_value = "browser"
        manager._unbind = None
        manager.device_dict = {"browser": {"connected": True}}
        manager.executor = SimpleNamespace(paused=True)
        manager._session = session = Mock()
        app = Mock(device_manager=manager, exit_event=threading.Event())
        events = []
        session.close.side_effect = lambda: events.append(("close", app.exit_event.is_set()))
        app.quit.side_effect = lambda: events.append(("quit", app.exit_event.is_set()))
        with (
            patch("cloud.launcher.wait_for_daily_exit", return_value=True),
            patch("cloud.launcher.start_exit_watchdog") as watchdog,
            patch("cloud.launcher.terminate_local_game") as terminate,
        ):
            WindowChoiceApp._watch_daily_exit(app)
        self.assertEqual(events, [("close", True), ("quit", True)])
        watchdog.assert_called_once()
        terminate.assert_not_called()
        self.assertIsNone(manager._session)

    def test_child_session_uses_its_own_stop_handler(self):
        manager = WindowDevices.__new__(WindowDevices)
        manager._switch = threading.RLock()
        manager.config = Mock()
        manager.config.get.return_value = "pc"
        manager._session = None
        manager.hwnd_window = SimpleNamespace(is_child_session=True)
        with (
            patch.object(manager, "stop_hwnd") as stop,
            patch("cloud.launcher.terminate_local_game") as terminate,
        ):
            manager.close_scheduled_game()
        stop.assert_called_once_with()
        terminate.assert_not_called()

    def test_normal_shutdown_does_not_close_game(self):
        app = Mock(device_manager=Mock(spec=WindowDevices), exit_event=threading.Event())
        app.exit_event.set()
        with patch("cloud.launcher.start_exit_watchdog") as watchdog:
            WindowChoiceApp._watch_daily_exit(app)
        watchdog.assert_not_called()
        app.device_manager.close_scheduled_game.assert_not_called()
        app.quit.assert_not_called()

    def test_app_exits_even_if_the_game_disappears_during_shutdown(self):
        app = Mock(device_manager=Mock(spec=WindowDevices), exit_event=threading.Event())
        app.device_manager.close_scheduled_game.side_effect = OSError("gone")
        with (
            patch("cloud.launcher.wait_for_daily_exit", return_value=True),
            patch("cloud.launcher.start_exit_watchdog"),
            self.assertLogs("ok", level="ERROR"),
        ):
            WindowChoiceApp._watch_daily_exit(app)
        app.device_manager.close_scheduled_game.assert_called_once()
        app.quit.assert_called_once()

    def test_native_termination_requires_matching_path_and_same_window_owner(self):
        window = SimpleNamespace(hwnd=10, exe_full_path="C:/game/game.exe")
        for path, owner, allowed in (
            ("C:/other/game.exe", 22, False),
            (window.exe_full_path, 23, False),
            (window.exe_full_path, 22, True),
        ):
            with (
                self.subTest(path=path, owner=owner),
                patch("src.core.daily_exit.win32process.GetWindowThreadProcessId", side_effect=[(1, 22), (1, owner)]),
                patch("src.core.daily_exit.psutil.Process") as process,
            ):
                process.return_value.exe.return_value = path
                terminate_local_game(window, ["game.exe"])
                process.assert_called_once_with(22)
                self.assertEqual(process.return_value.terminate.called, allowed)
