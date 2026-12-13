import math
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.image.shiny_detector import ShinyBadge
from src.image.shiny_minimap import MinimapSupplement
from src.image.shiny_views import ShinyLayout
from src.route.base_scheduler import RoutePause
from src.route.shiny_scheduler import ShinyScheduler

FIXTURES = Path(__file__).parent / "fixtures" / "kibo"


class SupplementedHunt(ShinyScheduler):
    use_minimap_supplement = True


class TestMinimapSupplement(unittest.TestCase):
    def test_low_resolution_pulses_in_bgr_and_bgra(self):
        extra = MinimapSupplement()
        for name, ear in (("shiny_map_pulse_at_rim", (71, 93)), ("shiny_map_faint_core", (70, 64))):
            view = cv2.imread(str(FIXTURES / f"{name}.png"))
            assert view is not None
            for w, h, channels in ((960, 540, 3), (1280, 720, 4)):
                with self.subTest(name=name, width=w):
                    frame = np.zeros((h, w, channels), np.uint8)
                    x, y, r, b = ShinyLayout(w, h).minimap_rect
                    frame[y:b, x:r, :3] = cv2.resize(view, (r - x, b - y), interpolation=cv2.INTER_AREA)
                    before = frame.copy()
                    (badge,) = extra.badges(frame)
                    self.assertTrue(badge.minimap)
                    self.assertLessEqual(math.dist(badge.right_ear(), ear), 3)
                    np.testing.assert_array_equal(frame, before)

    def test_map_negatives(self):
        extra = MinimapSupplement()
        for name in (
            "minimap_empty_rings",
            "minimap_question",
            "shiny_arrow_hidden",
            "shiny_halo",
            "shiny_map_esc",
            "shiny_map_portal",
            "shiny_map_vs",
        ):
            with self.subTest(name=name):
                frame = np.zeros((1080, 1920, 3), np.uint8)
                view = cv2.imread(str(FIXTURES / f"{name}.png"))
                assert view is not None
                h, w = view.shape[:2]
                x = 17 if h == 256 else 0
                frame[:h, x : x + w] = view
                self.assertEqual(extra.badges(frame), ())

    def test_rim_candidate_cannot_suppress_badge_at_center_limit(self):
        extra = MinimapSupplement()
        frame = np.zeros((540, 960, 3), np.uint8)
        # Both boxes fit inside the disk. Their centers are 79 and 76 px from (128, 123).
        rows = np.array([[195, 110, 219, 136, 0.95, 0], [192, 110, 216, 136, 0.65, 0]], np.float32)
        with patch.object(extra, "_predict", return_value=rows):
            (badge,) = extra.badges(frame)
        self.assertAlmostEqual(badge.confidence, 0.65)

    def test_whole_box_must_fit_in_map_in_every_quadrant(self):
        extra = MinimapSupplement()
        frame = np.zeros((1080, 1920, 3), np.uint8)
        for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
            # A center at (±52, ±52) is within 76 px, but the far corner is beyond 94 px.
            x, y = 128 + sx * 52, 123 + sy * 52
            rows = np.array([[x - 16, y - 16, x + 16, y + 16, 0.95, 0]], np.float32)
            with self.subTest(sx=sx, sy=sy), patch.object(extra, "_predict", return_value=rows):
                self.assertEqual(extra.badges(frame), ())

    def test_model_failure_is_local_and_logged_once(self):
        extra = MinimapSupplement()
        frame = np.zeros((540, 960, 3), np.uint8)
        with (
            patch.object(extra, "_predict", side_effect=OSError("missing")) as predict,
            patch("src.image.shiny_minimap.logger") as logger,
        ):
            self.assertEqual(extra.badges(frame), ())
            self.assertEqual(extra.badges(frame), ())
            predict.assert_called_once()
            logger.error.assert_called_once()

    def test_opt_in_only_and_no_second_inference_after_confirmation(self):
        frame = np.zeros((540, 960, 3), np.uint8)
        hit = ShinyBadge(65, 48, 12, 13, 0.9, True)
        task = Mock(tr=str)
        with (
            patch("src.route.shiny_scheduler.MinimapSupplement") as fallback,
            patch("src.image.kibo_hunt.special_kibo_badges", return_value=()) as scan,
        ):
            ShinyScheduler(task, None).on_frame(frame)
            fallback.assert_not_called()
            scheduler = SupplementedHunt(task, None)
            scan.return_value = (hit,)
            with self.assertRaises(RoutePause):
                scheduler.on_frame(frame)
            fallback.return_value.badges.assert_not_called()

    def test_supplement_uses_same_frame_and_masked_pause_notification(self):
        task = Mock(tr=str)
        scheduler = SupplementedHunt(task, None)
        frame = np.zeros((540, 960, 3), np.uint8)
        hit = ShinyBadge(65, 48, 12, 13, 0.9, True)
        masked = frame.copy()
        processor = Mock(return_value=masked)
        with (
            patch("src.image.kibo_hunt.special_kibo_badges", return_value=()),
            patch("src.image.shiny_minimap.MinimapSupplement.badges", return_value=(hit,)) as supplemental,
            patch.dict("src.route.shiny_scheduler.app_config", screenshot_processor=processor),
            self.assertRaises(RoutePause) as pause,
        ):
            scheduler.on_frame(frame)
        self.assertIs(supplemental.call_args.args[0], frame)
        self.assertIs(pause.exception.frame, frame)
        self.assertIs(pause.exception.notification_frame, masked)
        self.assertTrue(processor.call_args.args[0].any())
        self.assertFalse(frame.any())
        task.next_frame.assert_not_called()
