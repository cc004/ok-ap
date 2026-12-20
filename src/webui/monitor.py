"""Observe the executor without consuming capture frames or driving the game."""

import logging
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import cv2

from cloud.stream_recovery import _page
from src.image.frame_processes import uid_rect
from src.interaction.cloud_game import CloudCapture
from src.route.shiny_alert import ShinyAlert, notifications

_PRIVATE = re.compile(
    r"auth|login|credential|token|cookie|password|bearer|secret|session|ticket|smtp|config|"
    r"密码|授权|账号|帐号|登录|验证码|口令|邮箱|密钥|uid|https?://|@|[a-z]:[\\/]|[0-9]{7}|[a-z0-9_+=/-]{32}",
    re.I,
)


class TaskLog(logging.Handler):
    """Keep only a bounded, in-memory subset of task messages. Never read the application log."""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.lines = deque(maxlen=80)

    def emit(self, record):
        if record.threadName != "TaskExecutor" or record.exc_info:
            return
        message = record.getMessage()
        if "\n" not in message and not _PRIVATE.search(message):
            self.lines.append((int(record.created * 1000), record.levelname, message[:260]))


@dataclass
class Review:
    task: object
    alert: ShinyAlert
    pause_start: float
    approved: threading.Event = field(default_factory=threading.Event)


class Monitor:
    def __init__(self, executor, tr):
        self.executor = executor
        self.fields = {
            key: tr(title)
            for key, title in (("cycle", "轮次"), ("member", "当前成员"), ("section", "子路线"), ("point", "途径点"))
        }
        self.log = TaskLog()
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.review: Review | None = None
        self.identity = None
        self.revision = ""
        self.capture = executor.device_manager.capture_method
        self.phase = ""
        self.next_probe = 0.0
        self.probe: threading.Thread | None = None
        self.since = time.time()
        self.preview = None
        self.executor.enable_frame_snapshots()
        self.executor.review_shiny = self.review_shiny
        logging.getLogger("ok").addHandler(self.log)

    def close(self):
        with self.lock:
            self.closed.set()
            if self.executor.review_shiny == self.review_shiny:
                self.executor.review_shiny = None
            logging.getLogger("ok").removeHandler(self.log)
            self.log.close()

    def _active(self):
        ex = self.executor
        task = ex.current_task
        return (
            not self.closed.is_set()
            and not ex.exit_event.is_set()
            and task is not None
            and task.running
            and task.enabled
            and task in ex.onetime_tasks
            and ex.current_job is None
            and ex.exclusive_owner is None
        )

    def review_shiny(self, task, alert):
        """Called on the executor thread after notification and key cleanup."""
        with self.lock:
            if not self._active() or self.executor.current_task is not task or not self.executor.paused:
                return False
            self.review = review = Review(task, alert, self.executor.pause_start)
            self.identity = None
        try:
            while not self.closed.is_set():
                review.approved.wait(0.15)
                with self.lock:
                    if (
                        not self._active()
                        or self.executor.current_task is not task
                        or not self.executor.paused
                        or self.executor.pause_start != review.pause_start
                    ):
                        return False
                    if review.approved.is_set():
                        task.unpause()
                        return not task.paused and not self.executor.paused
            return False
        finally:
            with self.lock:
                self.review = None
                self.identity = None

    def _state(self):
        ex = self.executor
        task = ex.current_task if self._active() else None
        mode = "idle"
        if task:
            if (
                self.review is not None
                and self.review.task is task
                and ex.paused
                and ex.pause_start == self.review.pause_start
            ):
                mode = "review"
            elif ex.paused or self.review is not None:
                mode = "locked"
            elif task.paused:
                mode = "paused"
            else:
                mode = "running"
        identity = (
            task,
            getattr(task, "start_time", None),
            mode,
            ex.pause_start,
            getattr(task, "_task_pause_started_at", None),
            ex.device_manager.capture_method,
        )
        if self.identity != identity:
            self.identity = identity
            self.revision = secrets.token_urlsafe(16)
        return task, mode

    def act(self, action, revision):
        with self.lock:
            task, mode = self._state()
            if not task or not revision or revision != self.revision:
                return False
            if mode == "running" and action == "pause":
                task.pause()
            elif mode == "paused" and action == "resume":
                task.unpause()
            elif (
                mode == "review"
                and action in ("caught", "false_alarm")
                and self.review
                and not self.review.approved.is_set()
            ):
                self.review.approved.set()
            else:
                return False
            self.identity = None
            logging.getLogger("ok").info("WebUI: %s", action)
            return True

    def _probe_cloud(self, capture):
        # Use only the existing page classifier's read path. Never navigate,
        # capture the login form or wait for Playwright on the executor thread.
        try:
            phase = _page(capture.session)
        except (AttributeError, ConnectionError, RuntimeError, OSError):
            phase = "unknown"
        with self.lock:
            if self.capture is capture and not self.closed.is_set():
                self.phase = (
                    phase
                    if phase in ("play", "login", "queue", "ended", "error", "lobby", "start", "resume")
                    else "unknown"
                )

    def _device(self):
        dm = self.executor.device_manager
        capture = dm.capture_method
        if capture is not self.capture:
            self.capture = capture
            self.phase = ""
            self.next_probe = 0.0
            self.since = time.time()
            self.preview = None
        cloud = getattr(dm, "cloud_selected", False)
        if capture is None:
            return "cloud_offline" if cloud else "offline"
        if cloud:
            if not capture.connected():
                self.phase = ""
                return "cloud_offline"
            if (
                isinstance(capture, CloudCapture)
                and time.monotonic() >= self.next_probe
                and (not self.probe or not self.probe.is_alive())
            ):
                self.next_probe = time.monotonic() + 6
                self.probe = threading.Thread(target=self._probe_cloud, args=(capture,), daemon=True)
                self.probe.start()
            return "cloud"
        return "native"

    def status(self):
        with self.lock:
            task, mode = self._state()
            info = task.info.copy() if task else {}
            fields = {key: str(info.get(title, ""))[:120] for key, title in self.fields.items()}
            alert = self.review.alert.saved_path if mode == "review" and self.review else None
            device = self._device()
            return dict(
                state=mode,
                revision=self.revision,
                device=device,
                phase=self.phase if device == "cloud" else "",
                task=task.name if task else "",
                route=getattr(task, "running_route_key", None) or "",
                **fields,
                alert=alert.name if alert else None,
                history=[p.name for p in notifications()[:12]],
                logs=list(self.log.lines),
                now=int(time.time() * 1000),
            )

    def frame(self):
        with self.lock:
            if self.closed.is_set() or self._device() not in ("native", "cloud") or self.phase not in ("", "play"):
                return None
            snapshot = self.executor.get_frame_snapshot()
            if snapshot is None:
                return None
            frame, stamp = snapshot
            if stamp <= self.since or self.capture is not self.executor.device_manager.capture_method:
                return None
            if self.preview is None or self.preview[0] != stamp:
                height, width = frame.shape[:2]
                x, y, w, h = uid_rect(width, height)
                frame[y : y + h, x : x + w] = 0
                if width > 1280:
                    frame = cv2.resize(frame, (1280, round(height * 1280 / width)), interpolation=cv2.INTER_AREA)
                ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if not ok:
                    return None
                self.preview = (stamp, encoded.tobytes())
            return self.preview
