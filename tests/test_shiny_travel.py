import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np
from ok.device.interaction import BaseInteraction

from src.image.shiny_detector import ShinyBadge
from src.interaction.cloud_game import CloudInteraction
from src.interaction.key_mapping import key_mapping
from src.route.base_scheduler import RoutePause
from src.route.navigation import RouteInputReleaseError, RouteKeys
from src.route.shiny_scheduler import ShinyScheduler, TravelSwitchScheduler
from src.route.store import RoutePose
from src.route.task import BaseRouteTask


class TestShinyTravel(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(key_mapping, "_bindings", {}))
        self.enterContext(patch("src.route.navigation.minimap_heading", return_value=0))
        self.heading = self.enterContext(patch("src.route.shiny_scheduler.minimap_heading", return_value=0))
        self.team = self.enterContext(
            patch("src.route.shiny_scheduler.TeamManager.team_state", return_value=(True, 0, 3))
        )
        self.task = Mock(enabled=True, paused=False, running_route_key="shiny", _control=None)
        self.task._can_drive.return_value = True
        self.device = Mock(spec=BaseInteraction)
        self.scheduler = self.task.scheduler = TravelSwitchScheduler(self.task, None)
        self.target = self.enterContext(patch.object(self.scheduler, "_target_visible", return_value=False))
        self.scan = self.enterContext(patch.object(self.scheduler._shiny_confirmation, "scan", return_value=()))

    def follow(self, *, flying=False, lift=0, distance=40, seconds=0.25):
        task = self.task
        locator = Mock(position=(0, 0))
        locator.locate.side_effect = lambda frame, **_: frame
        locator.area.projection.rotation_deg = 0
        flight = Mock() if flying else None
        if flight:
            flight.in_motion.side_effect = lambda frame, *_: (lift(frame) if callable(lift) else lift, 0)
        poses = [RoutePose((0, z), flying) for z in range(0, distance + 1, 2)]
        now = 0.0
        task.active_time.side_effect = lambda: now

        def frames():
            nonlocal now
            for pose in poses:
                BaseRouteTask._inspect_frame(task, pose.xz)
                yield pose.xz
                now += seconds

        task.loop.return_value = frames()
        with RouteKeys(self.device, task._can_drive) as keys:
            BaseRouteTask._follow_line(task, locator, poses, keys, flight)

    def test_walk_and_flight_preserve_forward_and_use_the_visible_slot(self):
        for flying, active, count, key in ((False, 0, 3, "2"), (True, 1, 2, "1")):
            with self.subTest(flying=flying):
                self.team.return_value = True, active, count
                self.device.reset_mock()
                self.follow(flying=flying)
                self.assertEqual(
                    self.device.method_calls,
                    [
                        call.send_key_down("w", activate=False),
                        call.send_key_down(key, activate=False),
                        call.send_key_up(key),
                        call.send_key_up("w"),
                    ],
                )

    def test_lift_inside_a_sample_delays_switch_until_a_full_forward_sample(self):
        self.scheduler._travel_seconds = 2.8
        self.follow(flying=True, seconds=0.08, lift=lambda frame: int(frame[1] == 2))
        # The first 6 m included Space. Only the next 6 m count.
        self.team.assert_called_once_with((0, 12))

    def test_no_switch_during_editor_preview_lift_descent_braking_or_missing_fixes(self):
        self.task.running_route_key = None
        self.follow()
        self.task.running_route_key = "shiny"
        self.follow(flying=True, lift=1)
        self.follow(flying=True, lift=-1)
        self.follow(seconds=0.8)
        self.follow(distance=30)
        self.team.assert_not_called()
        self.assertFalse(any(c.args[0].isdigit() for c in self.device.send_key_down.call_args_list))

    def test_default_scheduler_and_zero_interval_do_not_switch(self):
        self.scheduler.switch_interval = 0
        self.follow()
        self.task.scheduler = ShinyScheduler(self.task, None)
        self.task.scheduler._shiny_confirmation.scan = Mock(return_value=())
        self.follow()
        self.team.assert_not_called()

    def test_shiny_pause_preempts_the_due_switch_and_releases_movement(self):
        def scan(frame, method):
            if frame == (0, 24):
                raise RoutePause("shiny", frame)
            return ()

        self.scan.side_effect = scan
        with self.assertRaises(RoutePause):
            self.follow()
        self.device.send_key_down.assert_called_once_with("w", activate=False)
        self.device.send_key_up.assert_called_once_with("w")

    def test_field_candidate_defers_switch_through_a_missed_frame(self):
        confirmation = self.scheduler._shiny_confirmation
        badge = ShinyBadge(20, 10, 12, 13, 0.99, False)
        with RouteKeys(self.device, self.task._can_drive) as keys:
            keys.set("w")
            for now, candidates in ((0, (badge,)), (0.1, ()), (0.2, (badge,))):
                frame = np.zeros((32, 32, 3), np.uint8)
                if confirmation.update(frame, candidates, now):
                    self.assertEqual(now, 0.2)
                    break
                self.scheduler.on_travel(frame, 3.0, keys, flying=True)
            else:
                self.fail("The second sighting should confirm the marker")
        self.device.send_key_down.assert_called_once_with("w", activate=False)

    def test_wait_for_safe_hud_without_catching_up_on_missed_switches(self):
        with RouteKeys(self.device, self.task._can_drive) as keys:
            keys.set("w")

            def tick():
                self.scheduler.on_travel(None, 0.25, keys, flying=False)

            self.team.return_value = False, -1, 0
            for _ in range(25):
                tick()
            self.team.return_value = True, 0, 1
            tick()
            self.team.return_value = True, 2, 3
            self.heading.return_value = None
            tick()
            self.heading.return_value = 0
            self.target.return_value = True
            tick()
            self.target.return_value = False
            self.scheduler.combat.state.active = True
            tick()
            self.scheduler.combat.state.active = False
            self.task.paused = True
            tick()
            self.task.paused = False
            self.task.enabled = False
            tick()
            self.task.enabled = True
            self.device.send_key_down.assert_called_once_with("w", activate=False)
            tick()
            tick()
            self.assertEqual(
                self.device.send_key_down.call_args_list, [call("w", activate=False), call("1", activate=False)]
            )

    def test_cloud_press_is_mapped_and_bounded_and_does_not_release_movement(self):
        key_mapping._bindings.update({"w": "u", "2": "k"})
        session = Mock(hwnd=12)
        device = CloudInteraction(SimpleNamespace(session=session, connected=lambda: True), SimpleNamespace(hwnd=12))
        with RouteKeys(device, self.task._can_drive) as keys:
            keys.set("w")
            self.assertTrue(keys.tap_while_moving("2", can_tap=self.scheduler._can_switch))
            self.assertEqual(set(device.keys), {"KeyU"})
        events = [c.kwargs for c in session.call.call_args_list]
        self.assertEqual(
            [(e["code"], e["type"]) for e in events],
            [("KeyU", "keyDown"), ("KeyK", "keyDown"), ("KeyK", "keyUp"), ("KeyU", "keyUp")],
        )
        self.assertLess(events[1]["key_deadline"], events[0]["key_deadline"])

    def test_failed_cloud_renewals_do_not_authorize_a_switch(self):
        self.scheduler.switch_interval = 0.25
        self.device = Mock()
        self.device.hold_route_key.side_effect = lambda key, *args, **kwargs: self.device.hold_route_key.call_count == 1
        self.follow()
        self.assertGreater(self.device.hold_route_key.call_count, 1)
        self.assertEqual({c.args[0] for c in self.device.hold_route_key.call_args_list}, {"w"})
        self.device.press_while_moving.assert_not_called()
        self.device.send_key_up.assert_called_once_with("w")

    def test_cloud_waits_for_other_inputs_and_does_not_use_an_expired_forward_press(self):
        session = Mock(hwnd=12)
        device = CloudInteraction(SimpleNamespace(session=session, connected=lambda: True), SimpleNamespace(hwnd=12))
        with RouteKeys(device, self.task._can_drive) as keys:
            keys.set("w")
            device.send_key_down("ctrl")
            self.assertFalse(keys.tap_while_moving("2", can_tap=self.scheduler._can_switch))
            device.send_key_up("ctrl")
            device.mouse_down()
            self.assertFalse(keys.tap_while_moving("2", can_tap=self.scheduler._can_switch))
            device.mouse_up()
            device.key_deadlines["KeyW"] = 0
            self.assertFalse(keys.tap_while_moving("2", can_tap=self.scheduler._can_switch))
        self.assertNotIn("Digit2", [c.kwargs.get("code") for c in session.call.call_args_list])

    def test_cancel_during_cloud_dispatch_or_remap_must_not_tap(self):
        session = Mock(hwnd=12)
        device = CloudInteraction(SimpleNamespace(session=session, connected=lambda: True), SimpleNamespace(hwnd=12))
        with RouteKeys(device, self.task._can_drive) as keys:
            keys.set("w")
            session.call.reset_mock()
            with patch.object(key_mapping, "_bindings", {"2": "w"}):
                self.assertFalse(keys.tap_while_moving("2", can_tap=self.scheduler._can_switch))
            allowed = Mock(side_effect=[True, False])
            self.assertFalse(keys.tap_while_moving("2", can_tap=allowed))
            self.assertEqual(allowed.call_count, 2)
            session.call.assert_not_called()
            self.assertEqual(set(device.keys), {"KeyW"})

    def test_refused_release_is_retried_and_still_reported_if_unconfirmed(self):
        self.device.send_key_up.side_effect = lambda key: key != "2"
        with self.assertRaises(RouteInputReleaseError), RouteKeys(self.device, self.task._can_drive) as keys:
            keys.set("w")
            keys.tap_while_moving("2", can_tap=self.scheduler._can_switch)
        self.assertEqual(self.device.send_key_up.call_args_list, [call("2"), call("2"), call("w")])
