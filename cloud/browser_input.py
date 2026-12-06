"""Deliver game input on the Playwright loop, independently of WebRTC frame reads."""

import asyncio
import time
from contextlib import suppress
from dataclasses import dataclass


@dataclass
class Press:
    fields: dict
    expires: float | None
    timer: asyncio.TimerHandle | None = None
    releasing: bool = False


class BrowserInput:
    def __init__(self, page, cdp):
        self.page = page
        self.cdp = cdp
        self.lock = asyncio.Lock()
        self.held = {}
        self.stamp = None
        self.closed = False

    def _forget(self, control):
        press = self.held.pop(control)
        if press.timer:
            press.timer.cancel()

    def _schedule(self, control, press, delay):
        if press.timer:
            press.timer.cancel()
        if self.closed:
            return

        async def when_due():
            async with self.lock:
                if self.held.get(control) is press and press.timer is timer:
                    with suppress(Exception):  # _release schedules a retry while the press is owned.
                        await self._release(control, press)

        loop = asyncio.get_running_loop()
        timer = press.timer = loop.call_later(max(0., delay), lambda: loop.create_task(when_due()))

    async def _receipt(self, direction, control, stamp):
        return await self.page.evaluate("args => window.__okApReceived?.(...args)", [direction, control, stamp])

    async def _release(self, control, press, args=None):
        press.releasing = True
        stamp = press.fields["timestamp"]
        try:
            state = await self.page.evaluate("args => window.__okApReleaseState?.(...args)", [control, stamp])
            if state in ("delivered", "replaced", "unpressed"):
                self._forget(control)
                return True
            if state != "ready":
                return False
            fields = press.fields.copy()
            active = [other.fields for other in self.held.values() if not other.releasing]
            keys = {f.get("key") for f in active}
            mods = sum(bit for key, bit in (("Alt", 1), ("Control", 2), ("Shift", 8)) if key in keys)
            fields["modifiers"] = args["modifiers"] if args else mods
            if control.startswith("key:"):
                fields.pop("autoRepeat", None)
                fields["type"] = "keyUp"
                method = "Input.dispatchKeyEvent"
            else:
                fields["type"] = "mouseReleased"
                buttons = {f.get("button") for f in active}
                mask = sum(bit for button, bit in (("left", 1), ("right", 2), ("middle", 4)) if button in buttons)
                fields["buttons"] = args["buttons"] if args else mask
                method = "Input.dispatchMouseEvent"
            await self.cdp.send(method, fields)
            if not await self._receipt("up", control, stamp):
                return False
            self._forget(control)
            return True
        finally:
            if self.held.get(control) is press:
                self._schedule(control, press, .15)

    async def send(self, op, fields, deadline):
        key = op == "key"
        control = "key:" + fields["code"] if key else "mouse:" + fields.get("button", "")
        kind = fields["type"]
        down = kind in ("keyDown", "mousePressed")
        keep = fields.pop("keepHeld", False)
        if keep and not (key and down and deadline is not None):
            return False
        x, y = (0, 0) if key else (fields["x"], fields["y"])
        async with self.lock:
            if self.closed:
                return False
            if kind in ("keyUp", "mouseReleased"):
                press = self.held.get(control)
                return press is None or await self._release(control, press, fields)
            if not (down or kind in ("mouseMoved", "mouseWheel")) or not (0 <= x < 1920 and 0 <= y < 1080):
                return False
            while True:
                point = await self.page.evaluate("args => window.__okApArm?.(...args)", [control if key else "mouse", x, y])
                if not point:
                    return False
                px, py, stamp, pressed = point
                if self.stamp != stamp:
                    for old in list(self.held):
                        self._forget(old)
                    self.stamp = stamp
                previous = self.held.get(control)
                now = time.monotonic()
                if deadline is not None and deadline <= now:
                    return None
                if not down or not previous or not (keep or previous.releasing):
                    break
                if keep and pressed and not previous.releasing and (previous.expires is None or previous.expires > now):
                    previous.expires = deadline
                    self._schedule(control, previous, deadline - now)
                    return True
                if not await self._release(control, previous):
                    return False
            fields["timestamp"] = stamp
            if not key:
                fields.update(x=px, y=py)
            method = "Input.dispatchKeyEvent" if key else "Input.dispatchMouseEvent"
            if down:
                if key and previous is None:
                    fields["autoRepeat"] = False
                press = self.held[control] = Press(fields, deadline)
                receipt = None
                try:
                    await self.cdp.send(method, fields)
                    receipt = await self._receipt("down", control, stamp)
                    return receipt is True
                finally:
                    if receipt is False:
                        self._forget(control)
                        if previous:
                            self.held[control] = previous
                    else:
                        if previous and previous.timer:
                            previous.timer.cancel()
                        if receipt is not True:
                            press.releasing = True
                            self._schedule(control, press, 0)
                        elif deadline is not None:
                            self._schedule(control, press, deadline - time.monotonic())
            await self.cdp.send(method, fields)
            if kind == "mouseMoved":
                for name, button in self.held.items():
                    if name.startswith("mouse:") and not button.releasing:
                        button.fields.update(x=px, y=py)
            return True

    async def release_all(self, *, closing=False):
        async with self.lock:
            self.closed |= closing
            first_error = None
            for control, press in list(self.held.items()):
                try:
                    await self._release(control, press)
                except Exception as exc:
                    first_error = first_error or exc
            if first_error and not closing:
                raise first_error
            return not self.held
