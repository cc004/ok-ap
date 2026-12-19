import unittest
from contextlib import nullcontext
from unittest.mock import Mock

import cv2
import numpy as np
from ok import WaitFailedException

from src.data.home_buildings import HomeBuilding
from src.home.buildings import BuildingNavigator
from src.home.production import QUANTITY_ROW_Y, ProductionPanel
from src.home.reading import HomeReadError
from src.home.scheduler import TerminalRunner
from src.image.home_buildings import building_scroll_distance
from src.interaction.cloud_game import CloudInteraction


class CloudBuildingTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.executor.interaction = Mock(spec=CloudInteraction)
        self.task.box_of_screen.return_value.crop_frame.side_effect = lambda frame: frame
        self._now = 0.0
        self.task.active_time = lambda: self._now
        self.task.sleep.side_effect = lambda seconds: setattr(self, "_now", self._now + seconds)
        self.nav = BuildingNavigator(self.task)
        self.nav.list_ready = Mock(side_effect=lambda f: f is not None)
        self.first = np.full((132, 240, 3), 60, dtype=np.uint8)
        self.last = self.first.copy()
        self.last[10:60, :, :] = 140

    def test_ignores_sprite_changes_at_top(self):
        animated = self.first.copy()
        animated[3:16, 21:43] = 240
        attempt = [
            None,
            animated,
            self.first,
            animated,
            self.first,
            animated,
            self.first,
            animated,
            self.first,
            animated,
        ]
        self.task.loop.return_value = [self.first, *attempt, *attempt, *attempt]
        self.assertTrue(self.nav.scroll(down=False))
        self.assertEqual(self.task.scroll_relative.call_count, 3)

    def test_waits_for_final_layout(self):
        self.task.loop.return_value = [
            self.first,
            None,
            self.first,
            self.last,
            self.last,
            self.last,
            self.last,
            self.last,
        ]
        self.assertFalse(self.nav.scroll(down=True))
        self.task.scroll_relative.assert_called_once()

    def test_unsettled_is_not_the_first_page(self):
        self.task.loop.return_value = [self.first, *[f for _ in range(4) for f in (self.last, self.first)]]
        with self.assertRaises(WaitFailedException):
            self.nav.scroll(down=False)

    def test_overlapping_views_index_the_same_card_once(self):
        scene = np.random.default_rng(1).integers(0, 256, (1114, 1920, 3), dtype=np.uint8)
        first, second = scene[:1080], scene[34:]
        self.assertEqual(building_scroll_distance(first, second), 34)
        runner = TerminalRunner(self.task)
        runner.nav = Mock(MAX_SCROLLS=2)
        runner.nav.scroll.return_value = False
        runner.nav.list_frame.side_effect = [first, second]
        cards = [Mock(), Mock(), Mock()]
        for box, y in zip(cards, (618, 584, 891), strict=True):
            box.center.return_value = (303, y)
        runner.nav.cards.side_effect = [{1: cards[0]}, {1: cards[1], 2: cards[2]}]
        job = Mock()
        job.recipe.buildings = (HomeBuilding.WORKSHOP,)
        runner._index([job], exhaustive=True)
        self.assertEqual(runner.locations[HomeBuilding.WORKSHOP], [(0, cards[0]), (1, cards[2])])

    def test_repeated_texture_does_not_merge_locations(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertIsNone(building_scroll_distance(frame, frame))


class CloudQuantityTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.executor.interaction = Mock(spec=CloudInteraction)
        self.task.executor.interaction.repeat_clicks.side_effect = nullcontext
        self.panel = ProductionPanel(BuildingNavigator(self.task), HomeBuilding.WORKSHOP)
        self.panel.has_red_ingredient_count = Mock(return_value=False)
        self.panel._quantity = Mock(side_effect=lambda frame: frame)
        self.task.click.return_value = True
        self.now = 0.0
        self.task.active_time = lambda: self.now
        self.task.sleep.side_effect = lambda seconds: setattr(self, "now", self.now + seconds)

    def preview(self, values, limit):
        self.task.loop.side_effect = lambda timeout, **_: values if timeout > 2 else [1] * 20
        return self.panel._quantity_preview(lambda _frame: True, limit)

    def tearDown(self):
        self.task.send_key.assert_not_called()
        for event in self.task.click.call_args_list:
            self.assertIn(event.args[0], (0.657, 0.678, 0.835, 0.858))
            self.assertEqual(event.args[1], QUANTITY_ROW_Y)

    def test_confirm_visible_cap(self):
        self.assertEqual(self.preview([1, 1, 45, 100, 100], 409), (100, 100))
        self.assertEqual(self.task.click.call_count, 1)

    def test_adjust_from_nearer_maximum_and_correct_overshoot(self):
        self.assertEqual(self.preview([1, 1, 500, 500, 330, 330, 331, 331], 331), (331, 331))
        clicks = self.task.click.call_args_list
        self.assertEqual([c.args[0] for c in clicks], [0.858] + [0.678] * 12 + [0.835])
        self.assertTrue(all(c.kwargs["down_time"] <= 0.05 for c in clicks))

    def test_delayed_max_does_not_trigger_a_second_input(self):
        self.assertEqual(self.preview([1, 1, 1, 1, None, 500, 500], 2926), (500, 500))
        self.task.click.assert_called_once()

    def test_maximum_already_selected_requires_a_visible_change(self):
        self.assertEqual(self.preview([500] * 16 + [499, 499, 500, 500], 2926), (500, 500))
        actions = [c.args[0] for c in self.task.click.call_args_list]
        self.assertIn(0.678, actions)
        self.assertEqual(actions[-1], 0.858)

    def test_never_confirm_overrun_or_lost_target(self):
        with self.assertRaises(HomeReadError):
            self.preview([1, 1, 500, 500, 500, 500, None], 210)
        self.task.click.reset_mock()
        self.task.loop.side_effect = None
        self.task.loop.return_value = [1, 1, 1]
        with self.assertRaises(HomeReadError):
            self.panel._quantity_preview(lambda _: False, 2)
        self.task.click.assert_not_called()

    def test_refused_button_is_not_a_limit(self):
        self.task.click.return_value = False
        with self.assertRaises(HomeReadError):
            self.preview([1, 1, 50, 50], 100)

    def test_adjust_step_without_entering_editor(self):
        self.assertEqual(self.preview([1, 1, 3, 3], 3), (3, 3))
        self.assertEqual(self.task.click.call_count, 2)

    def test_stalled_plus_cannot_confirm_unchanged_amount(self):
        with self.assertRaises(HomeReadError):
            self.preview([2] * 24, 60)

    def test_small_increments_do_not_end_a_large_request_early(self):
        frames = [1, 1, 500, 500] + [v for n in range(1, 11) for v in (n, n)]
        self.assertEqual(self.preview([*frames, 119, 119, 120, 120], 120), (120, 120))
        self.assertEqual(self.task.click.call_args_list[1].args[0], 0.657)

    def test_shortage_and_lost_recipe_block_further_buttons(self):
        self.panel.has_red_ingredient_count = Mock(side_effect=lambda frame: frame == -1)
        self.task.loop.return_value = [1, 1, None, 500, 500, -1, -1]
        self.assertEqual(self.panel._quantity_preview(lambda frame: frame != 500, 331), (-1, 0))
        self.task.click.assert_called_once()

    def test_old_max_response_cannot_confirm_a_new_selection(self):
        self.task.loop.return_value = [1, 1, -1, 90, 90]
        with self.assertRaises(HomeReadError):
            self.panel._quantity_preview(lambda frame: frame > 0, 350)

    def test_retries_dropped_buttons_only_after_waiting_for_feedback(self):
        self.task.click.side_effect = [False, True, True]
        self.assertEqual(self.preview([1] * 16 + [500, 500], 900), (500, 500))
        self.assertEqual([c.args[0] for c in self.task.click.call_args_list], [0.858] * 3)

    def test_step_group_stops_if_recipe_disappears(self):
        self.task.loop.return_value = [1, 1, -1, 1]
        self.panel._cloud_steps(lambda frame: frame > 0, 0.835, 6)
        self.assertEqual(self.task.click.call_count, 2)

    def test_large_batch_recounts_after_dropped_steps(self):
        count = 1

        def frames(*args, **kwargs):
            for _ in range(100):
                yield count

        def click(x, y, **kwargs):
            nonlocal count
            if x == 0.858:
                count = 500
            else:
                self.assertEqual(x, 0.678)
                if self.task.click.call_count % 5:
                    count -= 1
            return True

        self.task.loop.side_effect = frames
        self.task.click.side_effect = click
        self.assertEqual(self.panel._quantity_preview(lambda _: True, 331), (331, 331))
        self.assertGreater(self.task.click.call_count, 170)

    def test_minimum_misread_as_seven_is_checked_on_both_panel_layouts(self):
        panel = ProductionPanel(self.panel.nav, HomeBuilding.WORKSHOP)
        panel._text = Mock(return_value="7")
        for name in ("smeltery_default_0", "cooking_pot_all_recipes_3"):
            frame = cv2.imread(f"ok_templates/home_recipes_{name}.png")
            self.assertEqual(panel._quantity(frame), 1)
        frame = np.full((1080, 1920, 3), 245, np.uint8)
        cv2.putText(frame, "7", (1460, 840), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (35, 35, 35), 2)
        self.assertEqual(panel._quantity(frame), 7)
