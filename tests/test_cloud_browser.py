import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import win32gui

from cloud import browser, launcher
from cloud.route import RunRouteTask
from main_cloud import main
from src.core.base_game_task import BaseGameTask
from src.interaction import mouse
from src.interaction.cloud_game import CloudCapture, CloudInteraction
from src.route.navigation import RouteKeys
from src.route.store import RoutePose


class BrowserTests(unittest.TestCase):
    def test_check_opens_and_closes_the_requested_browser_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            for args, expected in [([], browser.PROFILE), (["--backend", "browser", "--profile", tmp], Path(tmp).resolve())]:
                with (self.subTest(args=args), patch("sys.argv", ["main_cloud.py", "--check", *args]),
                      patch("main_cloud.os.chdir"), patch("main_cloud.ctypes.windll.user32.SetProcessDpiAwarenessContext"),
                      patch.object(browser, "BrowserSession", autospec=True) as create, patch("cloud.launcher.check") as check):
                    main()
                    create.assert_called_once_with(expected)
                    create.return_value.start_browser.assert_called_once_with()
                    check.assert_called_once_with(create.return_value, 120, False)
                    create.return_value.close.assert_called_once_with()

    def test_unknown_backend_is_rejected_before_launch(self):
        with (patch("sys.argv", ["main_cloud.py", "--backend", "unsupported"]), patch("sys.stderr"),
              patch.object(browser, "BrowserSession") as create, self.assertRaises(SystemExit) as error):
            main()
        self.assertEqual(error.exception.code, 2)
        create.assert_not_called()

    @unittest.skipUnless(os.environ.get("OK_AP_CLOUD_TEST") == "1", "requires Windows with Microsoft Edge")
    def test_minimized_upstream_stream_and_route_input_offline(self):
        origin = "https://ap-fixture.invalid"
        fixture = (Path(__file__).parent / "fixtures/browser-stream.html").read_text(encoding="utf-8")
        requests = []
        messages = []

        class OfflineBrowser(browser.BrowserSession):
            async def _open_lobby(self):
                self.page.on("console", lambda msg: messages.append(msg.text.split("failed: ")[-1]) if msg.type == "error" else None)
                async def respond(route):
                    url = route.request.url
                    requests.append(url)
                    if url == origin + "/cloudgame/play":
                        await route.fulfill(content_type="text/html", body=fixture)
                    elif url == origin + "/cloudgame":
                        await route.fulfill(content_type="text/html", body="<title>Offline lobby</title><button>开始游戏</button>")
                    else:
                        await route.abort()
                await self.browser.route("**/*", respond)
                await self.page.goto(origin + "/cloudgame")

        # The browser has a fresh profile. Both possible pages use a reserved
        # test domain and are fulfilled in memory before any network request.
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(browser, "ORIGIN", origin),
              patch.object(browser, "GUARD", browser.GUARD.replace("https://azurpromilia.manjuu.com", origin))):
            session = OfflineBrowser(tmp)
            try:
                session.start_browser()
                self.assertTrue(win32gui.IsIconic(session.hwnd))
                self.assertNotEqual(session.hwnd, win32gui.GetForegroundWindow())
                window = SimpleNamespace(hwnd=session.hwnd)
                capture = CloudCapture(window, threading.Event(), session)
                device = CloudInteraction(capture, window)
                self.assertIsNone(capture.get_frame())
                self.assertFalse(session._screencasting)
                self.assertFalse(session.call("resume"), "The check must leave Start alone")
                with self.assertRaises(RuntimeError):
                    device.click(100, 100)
                session._run(session.page.goto(origin + "/cloudgame/play"))
                deadline = time.monotonic() + 10
                colors = set()
                while len(colors) < 2 and time.monotonic() < deadline:
                    frame = capture.get_frame()
                    if frame is not None:
                        self.assertEqual(frame.shape, (1080, 1920, 3))
                        self.assertGreater(frame[20, 20, 1], 80, "The game must fill the 1080p output")
                        colors.add(frame[440, 995, 0] > frame[440, 995, 2])
                    time.sleep(.04)
                self.assertEqual(len(colors), 2, (requests, messages))
                # The executor waits a second after a failed read. A live stream must
                # recover on its next request even when captures are spaced that far apart.
                time.sleep(1.)
                self.assertIsNotNone(capture.get_frame())
                self.assertFalse(device.send_key_down("a", max_hold=0))
                self.assertFalse(session._run(session.page.evaluate("events.some(e => e.code === 'KeyA')")))
                task = object.__new__(RunRouteTask)
                task._control = None
                task._executor = SimpleNamespace(device_manager=SimpleNamespace(hwnd_window=window),
                                                 interaction=device, paused=False, exit_event=threading.Event(), current_job=None)
                session._run(session.page.evaluate("""video.addEventListener('mousemove', e => {
                    if (e.isTrusted) window.turnX = (e.clientX - video.getBoundingClientRect().left)
                                                   * 1920 / video.getBoundingClientRect().width;
                })"""))
                with (patch.object(mouse, "window_input_handlers"), patch.object(BaseGameTask, "get_game_hwnd"),
                      patch.object(launcher, "og", SimpleNamespace(device_manager=SimpleNamespace(interaction=device))),
                      patch.object(mouse, "user32") as native):
                    launcher._bind_task_input(session)
                    with RouteKeys(device, task._can_drive) as moving:
                        moving.set("w")
                        self.assertTrue(task._route_turn(84, 0))
                        self.assertTrue(session._run(session.page.evaluate("walking")),
                                        "A minimized camera turn must finish before the movement lease expires")
                    self.assertAlmostEqual(session._run(session.page.evaluate("window.turnX")), 1044, delta=3)
                    self.assertEqual(native.mock_calls, [])
                session._run(session.page.evaluate("events.length = 0"))
                with RouteKeys(device, task._can_drive) as keys:
                    keys.set("w")
                    time.sleep(.30)
                    keys.set("w")
                    blocked, resume = threading.Event(), threading.Event()
                    read = session._webrtc.request

                    def stalled_frame():
                        blocked.set()
                        resume.wait(4)
                        return read()

                    with patch.object(session._webrtc, "request", side_effect=stalled_frame):
                        reader = threading.Thread(target=capture.get_frame)
                        reader.start()
                        try:
                            self.assertTrue(blocked.wait(2))
                            session._run(session.page.wait_for_function("!walking", polling=30, timeout=2000))
                            self.assertTrue(reader.is_alive())
                        finally:
                            resume.set()
                            reader.join(3)
                    self.assertGreater(session._run(session.page.evaluate("position")), 0)
                device.swipe(600, 400, 1350, 700, 100)
                device.scroll(750, 450, 1)
                events = session._run(session.page.evaluate("events"))
                self.assertEqual([e["kind"] for e in events if e["code"] == "KeyW"], ["keydown", "keyup"])
                up = next(e for e in events if e["kind"] == "mouseup")
                self.assertEqual(up["target"], "VIDEO")
                self.assertAlmostEqual(up["x"], 1350, delta=3)
                self.assertAlmostEqual(up["y"], 700, delta=3)
                self.assertTrue(any(e["kind"] == "wheel" for e in events))
                self.assertTrue(all(e["trusted"] for e in events))

                # Run the actual waypoint follower. The fixture encodes its position
                # into a grey patch in the video instead of drawing a real minimap.
                session._run(session.page.evaluate("position = 0"))
                time.sleep(.18)

                def frames(**_):
                    end = time.monotonic() + 6
                    while time.monotonic() < end:
                        if (frame := capture.get_frame()) is not None:
                            yield frame
                        time.sleep(.035)

                task.loop = frames
                task.active_time = time.monotonic
                locator = SimpleNamespace(position=(0, 0), area=SimpleNamespace(projection=SimpleNamespace(rotation_deg=0)),
                                          locate=lambda f, **_: (0, round(float(f[140, 200, 1]) / 8)))
                with RouteKeys(device, task._can_drive) as keys, patch("src.route.navigation.minimap_heading", return_value=0):
                    task._follow_line(locator, [RoutePose((0, z), False) for z in (0, 4, 8, 12)], keys)
                self.assertAlmostEqual(session._run(session.page.evaluate("position")), 12, delta=2)
                self.assertFalse(session._run(session.page.evaluate("walking")))
                self.assertFalse(device.keys)

                session._run(session.page.evaluate("events.length = 0"))
                device.send_key_down("d")
                device.mouse_down(1350, 700)
                session._run(session.page.evaluate("document.body.appendChild(document.createElement('input')).focus()"))
                with self.assertRaises(RuntimeError):
                    device.send_key_up("d")
                with self.assertRaises(RuntimeError):
                    device.mouse_up()
                session._run(session.page.evaluate("document.querySelector('input').remove()"))
                session._run(session.page.wait_for_function("events.some(e => e.code === 'KeyD' && e.kind === 'keyup') && "
                                                            "events.some(e => e.kind === 'mouseup' && e.target === 'VIDEO')",
                                                            polling=30, timeout=2000))
                device.send_key_up("d")
                device.mouse_up()
                receipt = session.inputs._receipt

                async def lose_press_reply(action, control, stamp):
                    if action == "down":
                        raise RuntimeError("fixture lost receipt")
                    return await receipt(action, control, stamp)

                with patch.object(session.inputs, "_receipt", side_effect=lose_press_reply):
                    with self.assertRaisesRegex(RuntimeError, "fixture lost receipt"):
                        device.send_key_down("u")
                    session._run(session.page.wait_for_function("events.some(e => e.code === 'KeyU' && e.kind === 'keyup')",
                                                                polling=30, timeout=2000))
                self.assertNotIn("KeyU", device.keys)
                device.send_key("u")
                self.assertNotEqual(session.hwnd, win32gui.GetForegroundWindow())
                self.assertTrue(win32gui.IsIconic(session.hwnd))
                device.send_key_down("z")
                session._run(session.page.evaluate("clearInterval(ticks)"))
                time.sleep(.8)
                self.assertIsNone(capture.get_frame(), "A frozen video must not be accepted")
                session._run(session.page.reload(wait_until="domcontentloaded"))
                session._run(session.page.wait_for_function("!!window.__okApSurface?.()", polling=30, timeout=5000))
                self.assertFalse(session._screencasting)
                device.send_key_up("z")
                device.send_key("z")
                self.assertEqual(session._run(session.page.evaluate("events.filter(e => e.code === 'KeyZ').map(e => e.kind)")),
                                 ["keydown", "keyup"])
                self.assertTrue(all(url.startswith(origin + "/") for url in requests), requests)
            finally:
                session.close()
