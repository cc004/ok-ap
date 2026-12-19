import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from src.core.base_mixin.map_mixin import MapMixin, MapUnavailableError
from src.data.lang import get_lang_accessor


class WorldLevelTest(unittest.TestCase):
    def play(self, frames, *, clicks=None, keys=None):
        task = Mock()
        task.click.side_effect = clicks
        task.send_key.side_effect = keys
        task.loop.return_value = frames
        task.tr.side_effect = str
        task._map_text.side_effect = lambda frame, key, region: (
            [SimpleNamespace(name=frame[key])] if key in frame else []
        )
        self.task = task
        MapMixin.ensure_lowest_world_level(task)

    def test_already_lowest(self):
        self.play([{"region_title": "map", "lowest_level": "Lv.1 - Lv.50"}])
        self.task.click.assert_not_called()
        self.task._return_map_hud.assert_called_once()

    def test_verify_label_before_applying_and_recheck_map(self):
        higher = {"region_title": "map", "level_range": "Lv.60 - Lv.90"}
        current = {"current_level": "current", "level_range": "Lv.60 - Lv.90"}
        next_level = {"enable_level": "apply", "level_range": "Lv.35 - Lv.70"}
        lowest = {"enable_level": "apply", "lowest_level": "Lv.1 - Lv.50"}
        self.play(
            [higher, higher]
            + [current] * 5
            + [next_level] * 2
            + [lowest] * 4
            + [{"region_title": "map", "lowest_level": "Lv.1 - Lv.50"}]
        )
        self.assertEqual(self.task.click.call_count, 4)
        self.assertEqual(self.task.click.call_args.args[0].name, "apply")
        self.task._return_map_hud.assert_called_once()

    def test_retry_refused_open_step_and_apply(self):
        region = {"region_title": "map", "level_range": "Lv.60 - Lv.90"}
        high = {"current_level": "current", "level_range": "Lv.60 - Lv.90"}
        low = {"enable_level": "apply", "lowest_level": "Lv.1 - Lv.50"}
        self.play(
            [region] * 2 + [high] * 4 + [low] * 3 + [{"region_title": "map", **low}],
            clicks=[False, True] * 3,
        )
        self.assertEqual(self.task.click.call_count, 6)
        self.assertEqual(self.task.click.call_args.args[0].name, "apply")
        self.task._return_map_hud.assert_called_once()

    def test_retry_refused_close(self):
        low = {"current_level": "current", "lowest_level": "Lv.1 - Lv.50"}
        self.play(
            [{"region_title": "map", "level_range": "Lv.60 - Lv.90"}]
            + [low] * 3
            + [{"region_title": "map", **low}],
            keys=[False, True],
        )
        self.assertEqual(self.task.send_key.call_count, 2)
        self.task._return_map_hud.assert_called_once()

    def test_ambiguous_or_missing_level_does_not_authorize_change(self):
        higher = {"region_title": "map", "level_range": "Lv.60 - Lv.90"}
        low = {"enable_level": "apply", "lowest_level": "Lv.1 - Lv.50"}
        with self.assertRaises(MapUnavailableError):
            self.play([higher, low, None, low, low | {"current_level": "current"}, {"enable_level": "apply"}])
        self.task._return_map_hud.assert_not_called()
        self.task.click.assert_called_once_with(0.156, 0.158, after_sleep=0.65)

    def test_transition_without_confirmed_map_is_not_success(self):
        with self.assertRaises(MapUnavailableError):
            self.play(
                [{"region_title": "map", "level_range": "Lv.60 - Lv.90"}]
                + [{"enable_level": "apply", "lowest_level": "Lv.1 - Lv.50"}] * 3
            )
        self.assertEqual(self.task.click.call_count, 2)

    def test_level_one_requires_the_entire_range(self):
        pattern = get_lang_accessor("zh_CN").map_ui.lowest_level
        self.assertTrue(pattern.search("Lv.1 - Lv.50"))
        self.assertFalse(pattern.search("Lv.11 - Lv.50"))
        self.assertFalse(pattern.search("Lv.1 - Lv.500"))
