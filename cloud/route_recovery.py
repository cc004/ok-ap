"""Bound recovery of cloud input failures without changing a recorded route."""
from ok.task.exceptions import TaskDisabledException
from playwright.async_api import Error as PlaywrightError

from cloud.stream_recovery import recover_stream
from src.combat.combat_state import CombatOutcome
from src.core.base_mixin.map_mixin import MapUnavailableError
from src.route.navigation import RouteNavigationError
from src.route.shiny_scheduler import ShinyScheduler
from src.tasks.onetime.run_route_task import RunRouteTask as NativeRunRouteTask


class CloudRouteStalled(TaskDisabledException):
    """An unattended retry would repeat the same unconfirmed operation."""


class NoRouteProgress(RouteNavigationError):
    pass


class CloudRouteRecovery(NativeRunRouteTask):
    reconnect_cloud_stream = staticmethod(recover_stream)

    def _map_input_state(self):
        session = self.executor.interaction.capture.session
        try:
            return session._run(session.page.evaluate("() => window.__okApMapInput?.() || null"))
        except (TimeoutError, ConnectionError, PlaywrightError):
            return None

    def _open_player_map(self):
        before = self._map_input_state()
        try:
            super()._open_player_map()
        except MapUnavailableError as exc:
            if type(exc) is not MapUnavailableError or not self._can_drive():
                raise
            state = self._map_input_state()
            self.logger.warning(f"Cloud map unconfirmed: {exc}; browser M before={before}, after={state}")
            frame = self.next_frame()  # Includes the route's shiny and cancel checks.
            if (not state or state["focus"] not in ("page", "game") or not self._map_hud(frame)
                    or not self._can_drive()):
                raise
            # Re-arm the official stream's input just as a click on the field would.
            # CloudInteraction targets only the authorized surface via the private browser.
            height, width = frame.shape[:2]
            self.click(width // 2, height // 2, down_time=0.08)
            self.sleep(0.2)
            super()._open_player_map()
        self.logger.info(f"Cloud map confirmed on stream: browser M before={before}, after={self._map_input_state()}")

    def _create_scheduler(self, route, factory):
        scheduler = super()._create_scheduler(route, factory)
        if isinstance(scheduler, ShinyScheduler) and route is not None:
            ShinyProgress(self, scheduler).attach()
        return scheduler


class ShinyProgress:
    # A productive fight extends the shorter deadline. A single waypoint can
    # never use a full ten-minute respawn period for repeated target checks.
    idle_seconds = 180
    point_seconds = 300

    def __init__(self, task, scheduler):
        self.task = task
        self.scheduler = scheduler
        self.inspect = scheduler.on_frame
        self.at_point = scheduler.on_point
        self.allow_retry = scheduler._retry_route
        self.last_fight = None
        self.recovering = False
        self.timeout_raised = False
        self.reconnected = False
        self.failures = 0
        self.last_point = self.last_activity = task.active_time()

    def attach(self):
        self.scheduler.on_frame = self.frame
        self.scheduler.on_point = self.point
        self.scheduler._retry_route = self.retry

    def frame(self, frame):
        self.inspect(frame)  # A shiny or manual cancellation takes precedence.
        if self.recovering or self.timeout_raised or not self.task.running_route_key:
            return
        now = self.task.active_time()
        fight = self.scheduler.combat.last_result
        if fight is not self.last_fight:
            self.last_fight = fight
            if fight and fight.entered and fight.outcome == CombatOutcome.ENDED:
                self.last_activity = now
        if now - self.last_activity >= self.idle_seconds or now - self.last_point >= self.point_seconds:
            self.timeout_raised = True
            raise NoRouteProgress("云游戏路线长时间没有完成新的点位")

    def point(self, index, lap):
        result = self.at_point(index, lap)
        self.last_point = self.last_activity = self.task.active_time()
        self.failures = 0
        self.reconnected = False
        self.timeout_raised = False
        return result

    def stop(self, message):
        self.task.log_error(message, notify=True)
        raise CloudRouteStalled(message)

    def retry(self, exc, segment, retried):
        if not self.allow_retry(exc, segment, retried):
            return False
        self.failures += 1
        if self.failures < 2 and not isinstance(exc, NoRouteProgress):
            return True
        if self.reconnected or not self.task.reconnect_cloud_stream:
            self.stop(f"云游戏路线恢复后仍未推进，已停止重试。最近错误为 {exc}")
        self.reconnected = True
        self.recovering = True
        self.task.logger.warning(f"云游戏路线连续未推进，重新连接当前串流：{exc}")
        try:
            self.task.reconnect_cloud_stream(self.task)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.stop(f"云游戏串流恢复失败，已停止重试。{error}")
        finally:
            self.recovering = False
        self.failures = 0
        self.timeout_raised = False
        self.last_point = self.last_activity = self.task.active_time()
        return True
