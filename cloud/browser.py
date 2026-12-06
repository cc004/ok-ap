"""ok-script's WebRTC capture for the official cloud game's dedicated browser."""

import asyncio
import logging
import threading
import time
from contextlib import suppress
from pathlib import Path

import cv2
import psutil
import win32con
import win32gui
import win32process
from ok.device.capture_methods.browser import FAKE_POINTER_LOCK_JS, BrowserCaptureMethod
from ok.device.capture_methods.browser_webrtc import PEER_CONNECTION_REGISTRY_JS, TAP_JS
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from cloud.browser_input import BrowserInput

HERE = Path(__file__).resolve().parent
PROFILE = HERE.parent / "cache/playwright"
ORIGIN = "https://azurpromilia.manjuu.com"
LOBBY = ORIGIN + "/cloudgame"
SIZE = (1920, 1080)
GUARD = (HERE / "input_guard.js").read_text(encoding="utf-8")

# ok-script can serve tap.latest repeatedly while a track is stalled. Sample the
# decoded frames in-page even while the route is busy or waiting to retry capture.
STREAM_STATE = """(() => {
  let tap, last, sampled, timer, updated = -Infinity, generation = 0;
  function sample() {
    const current = window.__okWebRtcTap;
    if (current !== tap) {
      tap = current; last = null; updated = -Infinity; generation++;
    }
    const frame = tap && !tap.ended && tap.latest;
    if (!frame) updated = -Infinity;
    else if (last && last !== frame) updated = sampled;
    last = frame;
    sampled = performance.now();
  }
  Object.defineProperty(window, '__okApStream', {value:() => {
    const s = window.__okApSurface?.();
    if (!s) return null;
    if (!timer) timer = setInterval(sample, 100);
    sample();
    const valid = last && tap.element === s.el &&
      (s.el.tagName === 'CANVAS' || s.el.srcObject?.getVideoTracks().includes(tap.source));
    const age = valid ? sampled - updated : Infinity;
    return [s.stamp, generation, s.x, s.y, s.width, s.height, Number.isFinite(age) ? age : null];
  }});
})()"""


class BrowserSession(BrowserCaptureMethod):
    def __init__(self, profile):
        self.profile = Path(profile).resolve()
        self.inputs = None
        self._screencasting = False
        self._close_lock = threading.Lock()
        super().__init__({"capture": "webrtc", "resolution": SIZE}, threading.Event())

    def _run(self, coro, timeout=12):
        # The general-purpose browser backend logs input errors. Routes need the
        # actual result so they can keep ownership of a refused release.
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, timeout), self.loop).result()

    def start_browser(self):
        self._run(self._start_browser_async(), timeout=45)

    async def _launch_browser_async(self):
        self.playwright = await async_playwright().start()
        # The upstream launcher brings its page to the foreground to find its HWND.
        # Keep its private Playwright pipe, create our first window minimized and
        # find it by the dedicated browser process, independently of its page title.
        self.browser = await self.playwright.chromium.launch_persistent_context(
            str(self.profile), channel="msedge", headless=False, ignore_default_args=True,
            viewport={"width": SIZE[0], "height": SIZE[1]}, device_scale_factor=1,
            args=["--remote-debugging-pipe", f"--user-data-dir={self.profile}", "--no-startup-window",
                  "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-background-networking",
                  "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                  "--disable-backgrounding-occluded-windows", "--disable-features=CalculateNativeWinOcclusion",
                  "--force-device-scale-factor=1", "--window-size=1920,1080"],
        )
        await self.browser.add_init_script(
            script=f"({FAKE_POINTER_LOCK_JS})();\n({PEER_CONNECTION_REGISTRY_JS})();\n{GUARD};\n{STREAM_STATE}"
        )
        browser_cdp = await self.browser.browser.new_browser_cdp_session()
        info = await browser_cdp.send("SystemInfo.getProcessInfo")
        pid = next(p["id"] for p in info["processInfo"] if p["type"] == "browser")
        self.exe_full_path = psutil.Process(pid).exe()
        async with self.browser.expect_page() as new_page:
            await browser_cdp.send("Target.createTarget", {"url": "about:blank", "newWindow": True,
                                                          "background": True, "windowState": "minimized"})
        self.page = await new_page.value
        await browser_cdp.detach()
        self.hwnd = await self._window_for(pid)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWMINNOACTIVE)
        cdp = await self.browser.new_cdp_session(self.page)
        await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})

        async def acknowledge(frame):
            with suppress(PlaywrightError):
                await cdp.send("Page.screencastFrameAck", {"sessionId": frame["sessionId"]})

        async def stop_on_navigation(frame):
            if frame == self.page.main_frame and self._screencasting:
                self._screencasting = False
                with suppress(PlaywrightError):
                    await cdp.send("Page.stopScreencast")

        cdp.on("Page.screencastFrame", acknowledge)
        self.page.on("framenavigated", stop_on_navigation)
        self.inputs = BrowserInput(self.page, cdp)
        await self._open_lobby()

    @staticmethod
    async def _window_for(pid):
        def collect(hwnd, found):
            if (win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1" and win32gui.IsWindowVisible(hwnd)
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
                found.append(hwnd)
            return True

        for _ in range(50):
            windows = []
            win32gui.EnumWindows(collect, windows)
            if len(windows) == 1:
                return windows[0]
            await asyncio.sleep(.05)
        raise RuntimeError("无法确定云游戏专用浏览器窗口")

    async def _open_lobby(self):
        await self.page.goto(LOBBY, wait_until="domcontentloaded")

    @property
    def executable(self):
        return self.exe_full_path

    def frame(self, busy_wait=0):
        return self.get_frame(busy_wait=busy_wait)

    async def _install_tap_async(self):
        # Only this document may connect to ok-script's loopback frame receiver.
        if not await self.page.evaluate("() => !!window.__okApSurface?.()"):
            return "no-video", None
        if not self._screencasting:
            # Minimized Chromium otherwise coalesces pointer moves at about 1 Hz.
            # Keep its compositor active. Game images still come from ok-script's WebRTC tap.
            self._screencasting = True
            try:
                await self.inputs.cdp.send("Page.startScreencast", {
                    "format": "jpeg", "quality": 10, "maxWidth": 16, "maxHeight": 9, "everyNthFrame": 30,
                })
            except (PlaywrightError, asyncio.CancelledError):
                self._screencasting = False
                raise
        if ORIGIN not in self._loopback_origins:
            try:
                # Recent Chromium versions split loopback from broader LAN access.
                await self.inputs.cdp.send("Browser.setPermission", {"permission": {"name": "loopback-network"},
                                                                    "setting": "granted", "origin": ORIGIN})
            except PlaywrightError:
                await self._allow_loopback_async(ORIGIN)
            else:
                self._loopback_origins.add(ORIGIN)
        status = await self.page.evaluate("args => window.__okApSurface?.() ? (" + TAP_JS + ")(args) : 'no-video'",
                                          {"wsUrl": self._webrtc.url})
        return status, (0, 0)

    def _webrtc_or_screenshot_frame(self):
        probe = "() => window.__okApStream?.()"
        started = time.monotonic()
        before = self._run_quietly(self.page.evaluate(probe))
        if not before:
            return None
        frame = self._webrtc_frame()
        after = self._run_quietly(self.page.evaluate(probe))
        if (frame is None or not after or before[:-1] != after[:-1] or before[-1] is None or after[-1] is None
                or before[-1] + (time.monotonic() - started) * 1000 > 650 or after[-1] > 650):
            return None
        _, _, x, y, width, height, _ = after
        game = frame[max(0, round(y)):round(y + height), max(0, round(x)):round(x + width)]
        if game.size == 0:
            return None
        return game if game.shape[:2] == SIZE[::-1] else cv2.resize(game, SIZE)

    def call(self, op, *, key_deadline=None, **fields):
        if self.exit_event.is_set():
            raise ConnectionError("云游戏浏览器已关闭")
        if op in ("key", "mouse"):
            return self._run(self.inputs.send(op, fields, key_deadline))
        if op == "release":
            return self._run(self.inputs.release_all())
        if op == "resume":
            return self._run(self.page.evaluate("() => window.__okApResume?.()"))
        if op == "text":
            return self._run(self.page.evaluate("text => window.__okApText?.(text)", fields["text"]))
        raise ValueError(f"未知云端操作 {op}")

    def close(self):
        with self._close_lock:
            if self.loop.is_closed():
                return
            self.exit_event.set()
            try:
                if self.inputs and self.connected():
                    try:
                        self._run(self.inputs.release_all(closing=True), timeout=2)
                    except (TimeoutError, PlaywrightError) as exc:
                        logging.getLogger(__name__).warning("Closing the cloud browser after input cleanup failed: %s", exc)
            finally:
                super().close()
                if not self.loop.is_running():
                    self.loop.close()
