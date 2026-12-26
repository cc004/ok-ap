"""ok-script 3.0.27 child-session host integration patch.

Wires OK-AzurPromilia's enhanced child-session interaction and agent wrapper
into ok-script without modifying the locked framework package:
- Redirects ``ok.child_session.host.agent_script`` to ``src/interaction/child_session_agent.py``
- Replaces ``DeviceManager``'s ``ChildSessionInteraction`` with ``GameChildSessionInteraction``
  (including migrating an already-initialized ``og.device_manager``)
- Propagates child-session WGC QPC timestamps onto ``ChildSessionCaptureMethod.frame_timestamp``
- Syncs ``full_path`` reported by the child-session agent back to ``pc_full_path``
- Supports stopping the game inside the child session on ``DeviceManager.stop_hwnd``
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from functools import wraps
from threading import local
from typing import Protocol, cast

import numpy as np
from ok import Logger, og

from src.core.game_lifecycle import lifecycle_for
from src.interaction import child_session_agent
from src.interaction.child_session import (
    ChildSessionLogonGuard,
    GameChildSessionInteraction,
    recover_stale_logon_guard,
)

logger = Logger.get_logger(__name__)

_PATCH_INSTALLED = False


def child_session_agent_script() -> str:
    return os.path.realpath(child_session_agent.__file__)


class _PatchableHost(Protocol):
    agent_script: Callable[[], str]
    StartupAppsLogonGuard: type


class _PatchableChildSessionTab(Protocol):
    _on_login_complete: Callable[..., object]
    _apply_status: Callable[..., object]
    _on_disconnected: Callable[..., object]
    stop_session: Callable[..., object]


class _PatchableClient(Protocol):
    frame: Callable[..., object]


class _PatchableChildCapture(Protocol):
    do_get_frame: Callable[..., object]
    get_frame: Callable[..., object]
    frame_timestamp: property


class _PatchableChildWindow(Protocol):
    bring_to_front: Callable[..., bool]


class _PatchableDeviceManagerModule(Protocol):
    ChildSessionInteraction: type


class _PatchableDeviceManager(Protocol):
    stop_hwnd: Callable[..., object]
    _report_child_session_window: Callable[..., object]


def install_child_session_patch() -> None:
    global _PATCH_INSTALLED
    if _PATCH_INSTALLED:
        return

    from ok.child_session import host
    from ok.child_session.client import AgentClient
    from ok.device import DeviceManager as device_manager_module
    from ok.device.capture_methods.child_session import ChildSessionCaptureMethod, ChildSessionWindow
    from ok.device.DeviceManager import DeviceManager
    from ok.device.interaction_methods.child_session import ChildSessionInteraction as BaseChildSessionInteraction

    # 1. Launch our project wrapper script in child sessions & install enhanced logon guard.
    recover_stale_logon_guard()
    host_target = cast(_PatchableHost, host)
    host_target.agent_script = child_session_agent_script
    host_target.StartupAppsLogonGuard = ChildSessionLogonGuard

    try:
        from ok.ui.qt.child_session.child_session_tab import ChildSessionTab
    except Exception:
        ChildSessionTab = None
    if ChildSessionTab is not None:
        original_on_login_complete = ChildSessionTab._on_login_complete
        original_apply_status = ChildSessionTab._apply_status
        original_on_disconnected = ChildSessionTab._on_disconnected
        original_stop_session = ChildSessionTab.stop_session

        def _controller_starting():
            return getattr(getattr(og.app, "start_controller", None), "starting", False)

        def _launch_game_in_child_session(tab, session_id: int) -> None:
            window_spec = host.window_spec(tab.windows_config or {})
            lifecycle = lifecycle_for(tab.device_manager)
            generation = tab._launch_generation

            def current():
                # Only read Python state here. Qt view access stays on the GUI thread.
                return (
                    not tab._disposed
                    and not tab._stopping
                    and tab._launch_generation == generation
                    and tab._auto_launched_session == session_id
                    and not _controller_starting()
                )

            def _worker() -> None:
                try:
                    lifecycle.auto_start_child(session_id, window_spec, tab.app_config, current)
                except Exception as exc:
                    logger.warning(f"auto-launch game in child session {session_id} failed: {exc}")

            threading.Thread(
                target=_worker,
                name=f"ChildSessionAutoLaunch-{session_id}",
                daemon=True,
            ).start()

        @wraps(original_on_login_complete)
        def on_login_complete_with_guard(self):
            if self._disposed or self._stopping or not self.view.is_connected:
                return
            guard = getattr(self, "_startup_guard", None)
            notify = getattr(guard, "on_login_complete", None)
            if callable(notify):
                notify()
            return original_on_login_complete(self)

        @wraps(original_apply_status)
        def apply_status_with_auto_launch(self, status):
            result = original_apply_status(self, status)
            # 3.0.27 只把当前连接接受的响应写入 _status。重连前排队的旧响应不能启动游戏。
            if self._disposed or self._stopping or self._status is not status:
                return result
            info = status.get("agent") if isinstance(status, dict) else None
            session = status.get("session") if isinstance(status, dict) else None
            if (
                getattr(self.view, "is_connected", False)
                and getattr(self, "_agent_ready", False)
                and session is not None
                and isinstance(info, dict)
            ):
                if info.get("exists") or lifecycle_for(self.device_manager).offline:
                    self._auto_launched_session = session
                elif getattr(self, "_auto_launched_session", None) != session:
                    self._auto_launched_session = session
                    if _controller_starting():
                        logger.info(
                            f"child session {session} ready while StartController is starting; deferring launch"
                        )
                    else:
                        _launch_game_in_child_session(self, session)
            return result

        @wraps(original_on_disconnected)
        def on_disconnected_reset_auto_launch(self, reason):
            self._auto_launched_session = None
            return original_on_disconnected(self, reason)

        @wraps(original_stop_session)
        def stop_session_reset_auto_launch(self):
            result = original_stop_session(self)
            if not getattr(self.view, "is_connected", False):
                self._auto_launched_session = None
            return result

        tab_target = cast(_PatchableChildSessionTab, ChildSessionTab)
        tab_target._on_login_complete = on_login_complete_with_guard
        tab_target._apply_status = apply_status_with_auto_launch
        tab_target._on_disconnected = on_disconnected_reset_auto_launch
        tab_target.stop_session = stop_session_reset_auto_launch

    # 2. Preserve child-session WGC QPC timestamps across TCP frame fetches.
    original_client_frame = AgentClient.frame

    @wraps(original_client_frame)
    def client_frame_with_timestamp(self):
        reply, payload = self.request("frame")
        if not hasattr(self, "_frame_timestamps"):
            self._frame_timestamps = local()
        if not payload:
            self._frame_timestamps.value = None
            return None
        self._frame_timestamps.value = reply.get("ts")
        return np.frombuffer(payload, np.uint8).reshape(reply["h"], reply["w"], 3)

    original_capture_do_get_frame = ChildSessionCaptureMethod.do_get_frame
    original_capture_get_frame = ChildSessionCaptureMethod.get_frame

    @wraps(original_capture_do_get_frame)
    def capture_do_get_frame(self):
        frame = original_capture_do_get_frame(self)
        if not hasattr(self, "_capture_timestamps"):
            self._capture_timestamps = local()
        if frame is None:
            self._capture_timestamps.value = None
        else:
            client_ts = getattr(getattr(self.client, "_frame_timestamps", None), "value", None)
            self._capture_timestamps.value = client_ts
        return frame

    @wraps(original_capture_get_frame)
    def capture_get_frame(self, busy_wait=0):
        timestamps = getattr(self, "_capture_timestamps", None)
        if timestamps is not None:
            timestamps.value = None
        frame = original_capture_get_frame(self, busy_wait=busy_wait)
        if frame is None and hasattr(self, "_capture_timestamps"):
            self._capture_timestamps.value = None
        return frame

    def capture_frame_timestamp(self):
        return getattr(getattr(self, "_capture_timestamps", None), "value", None)

    cast(_PatchableClient, AgentClient).frame = client_frame_with_timestamp
    capture_target = cast(_PatchableChildCapture, ChildSessionCaptureMethod)
    capture_target.do_get_frame = capture_do_get_frame
    capture_target.get_frame = capture_get_frame
    capture_target.frame_timestamp = property(capture_frame_timestamp)

    # 2b. Invalidate the 1s window_info cache whenever bring_to_front succeeds.
    original_bring_to_front = ChildSessionWindow.bring_to_front

    @wraps(original_bring_to_front)
    def bring_to_front_refresh(self):
        ok = original_bring_to_front(self)
        if ok:
            with self._lock:
                self._info_time = 0
        return ok

    cast(_PatchableChildWindow, ChildSessionWindow).bring_to_front = bring_to_front_refresh

    # 3. Use GameChildSessionInteraction whenever DeviceManager selects ChildSession.
    cast(_PatchableDeviceManagerModule, device_manager_module).ChildSessionInteraction = GameChildSessionInteraction

    # 4. Extend DeviceManager.stop_hwnd and _report_child_session_window.
    original_stop_hwnd = DeviceManager.stop_hwnd
    original_report_window = DeviceManager._report_child_session_window

    @wraps(original_stop_hwnd)
    def stop_hwnd(self):
        lifecycle_for(self).stop_window(self.hwnd_window)

    @wraps(original_report_window)
    def report_child_session_window(self, pc_device):
        original_report_window(self, pc_device)
        if self._active_capture() != device_manager_module.CHILD_SESSION:
            return
        capture = self.capture_method
        if not isinstance(capture, ChildSessionCaptureMethod):
            return
        info = capture.hwnd_window.info()
        full_path = info.get("full_path") if isinstance(info, dict) else None
        if full_path:
            capture.hwnd_window.exe_full_path = full_path
            pc_device["full_path"] = full_path
            if full_path != self.config.get("pc_full_path"):
                self.config["pc_full_path"] = full_path

    dm_target = cast(_PatchableDeviceManager, DeviceManager)
    dm_target.stop_hwnd = stop_hwnd
    dm_target._report_child_session_window = report_child_session_window

    # 5. Migrate already-constructed DeviceManager if ChildSession was saved in devices.json.
    dm = getattr(og, "device_manager", None)
    if dm is not None:
        if getattr(dm, "win_interaction_class", None) is BaseChildSessionInteraction:
            dm.win_interaction_class = GameChildSessionInteraction
        interaction = getattr(dm, "interaction", None)
        if isinstance(interaction, BaseChildSessionInteraction) and not isinstance(
            interaction, GameChildSessionInteraction
        ):
            dm.interaction = GameChildSessionInteraction(
                interaction.capture,
                hwnd_window=getattr(interaction, "hwnd_window", None),
                client=getattr(interaction, "_client", None),
            )

    _PATCH_INSTALLED = True
    logger.info("child_session_patch installed")
