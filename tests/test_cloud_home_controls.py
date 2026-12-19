import unittest
from unittest.mock import Mock

import numpy as np
from ok import WaitFailedException

from src.data.home_buildings import HomeBuilding
from src.home.buildings import BuildingNavigator
from src.home.production import QUANTITY_ROW_Y, ProductionPanel
from src.home.reading import HomeReadError
from src.interaction.cloud_game import CloudInteraction


class CloudBuildingTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.executor.interaction = Mock(spec=CloudInteraction)
        self.task.box_of_screen.return_value.crop_frame.side_effect = lambda frame: frame
        self.nav = BuildingNavigator(self.task)
        self.nav.list_ready = Mock(side_effect=lambda f: f is not None)
        self.first = np.full((132, 240, 3), 60, dtype=np.uint8)
        self.last = self.first.copy()
        self.last[10:60, :, :] = 140

    def test_ignores_sprite_changes_at_top(self):
        animated = self.first.copy()
        animated[3:16, 21:43] = 240
        self.task.loop.side_effect = [[self.first, self.first]] + [[None, animated, self.first, animated]] * 3
        self.assertTrue(self.nav.scroll(down=False))
        self.assertEqual(self.task.scroll_relative.call_count, 3)

    def test_waits_for_final_layout(self):
        self.task.loop.side_effect = [[self.first, self.first], [None, self.first, self.last, self.last]]
        self.assertFalse(self.nav.scroll(down=True))
        self.task.scroll_relative.assert_called_once()

    def test_unsettled_is_not_the_first_page(self):
        self.task.loop.side_effect = [[self.first, self.first], [self.last, self.first] * 4]
        with self.assertRaises(WaitFailedException):
            self.nav.scroll(down=False)


class CloudQuantityTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.executor.interaction = Mock(spec=CloudInteraction)
        self.panel = ProductionPanel(BuildingNavigator(self.task), HomeBuilding.WORKSHOP)
        self.panel.has_red_ingredient_count = Mock(return_value=False)
        self.panel._quantity = Mock(side_effect=lambda frame: frame)
        self.task.click.return_value = True

    def preview(self, values, limit):
        self.task.loop.return_value = values
        return self.panel._quantity_preview(lambda _frame: True, limit)

    def tearDown(self):
        self.task.send_key.assert_not_called()
        for event in self.task.click.call_args_list:
            self.assertIn(event.args[0], (0.657, 0.678, 0.835, 0.858))
            self.assertEqual(event.args[1], QUANTITY_ROW_Y)

    def test_confirm_visible_cap(self):
        self.assertEqual(self.preview([1, 1, 45, 100, 100], 409), (100, 100))
        self.assertEqual(self.task.click.call_count, 1)

    def test_revisit_after_maximum_exceeds_request(self):
        self.assertEqual(self.preview([1, 1, 500, 500, 1, 1, 330, 330, 331, 331], 331), (331, 331))
        self.assertEqual([c.args[0] for c in self.task.click.call_args_list], [0.858, 0.657, 0.835, 0.835])

    def test_never_confirm_overrun_or_lost_target(self):
        with self.assertRaises(HomeReadError):
            self.preview([1, 1, 500, 500, 500, 500, None], 210)
        self.task.click.reset_mock()
        self.task.loop.return_value = [1, 1, 1]
        with self.assertRaises(HomeReadError):
            self.panel._quantity_preview(lambda _: False, 2)
        self.task.click.assert_not_called()

    def test_refused_button_is_not_a_limit(self):
        self.task.click.return_value = False
        with self.assertRaises(HomeReadError):
            self.preview([1, 1, 50, 50], 100)

    def test_adjust_step_without_entering_editor(self):
        self.assertEqual(self.preview([1, 1, 2, 2, 3, 3], 3), (3, 3))
        self.assertEqual(self.task.click.call_count, 2)

    def test_stalled_plus_cannot_confirm_unchanged_amount(self):
        with self.assertRaises(HomeReadError):
            self.preview([2] * 24, 60)

    def test_verified_partial_batch_is_bounded(self):
        frames = [1, 1, 500, 500] + [v for n in range(1, 10) for v in (n, n)]
        self.assertEqual(self.preview(frames, 120), (9, 9))
