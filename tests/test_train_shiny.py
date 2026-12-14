"""Ensure label integrity and reproducible training-only augmentation."""

import csv
import hashlib
import json
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from src.image.shiny_views import ShinyLayout


class TestReviewLimit(unittest.TestCase):
    def test_limit_preserves_positive_scores_and_only_lowers_other_scores(self):
        from src.image.shiny_detector import REVIEW_LOGIT
        from tools.refine_shiny_review import fit_limit

        weights, bias = np.array([1.0, 0.0]), 0.0
        positive = np.array([[5.0, 0.0], [8.0, 0.0]])
        negative = np.array([[5.0, 1.0], [7.0, 1.0]])
        w, b = fit_limit(positive, negative, weights, bias)
        rows = np.vstack((positive, negative, [1.0, -1.0]))
        original = rows @ weights + bias
        limited = np.minimum(original, rows @ w + b)
        np.testing.assert_array_equal(limited[:2], original[:2])
        self.assertTrue(np.all(limited[2:4] < REVIEW_LOGIT))
        self.assertLessEqual(limited[-1], original[-1])

    def test_conflicting_labels_block_export(self):
        from tools.refine_shiny_review import fit_limit

        identical = np.array([[6.0]])
        with self.assertRaises(ValueError):
            fit_limit(identical, identical, np.array([1.0]), 0.0)


@unittest.skipUnless(find_spec("yaml"), "Reviewed dataset manifests require the dev or train group")
class TestOriginalTraining(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.dataset = self.root / "minimap"
        self.rows = {}
        for i, split in enumerate(("train", "val", "test")):
            frame = np.full((270, 480, 3), 20 + i, np.uint8)
            view = ShinyLayout(480, 270).minimap_view(frame)
            source = self.root / f"{split}.png"
            image = self.dataset / "images" / split / "one.png"
            image.parent.mkdir(parents=True)
            (self.dataset / "labels" / split).mkdir(parents=True)
            source.write_bytes(cv2.imencode(".png", frame)[1].tobytes())
            image.write_bytes(cv2.imencode(".png", view)[1].tobytes())
            self.rows[split] = {
                "view": "minimap",
                "split": split,
                "group": f"flight-{i}",
                "image": image.relative_to(self.root).as_posix(),
                "source": str(source),
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "pixels": hashlib.sha256(view).hexdigest(),
            }
        (self.dataset / "data.yaml").write_text(
            "train: images/train\nval: images/val\ntest: images/test\nnames: [shiny]\n", encoding="utf-8"
        )
        self.write_labels(0.51)

    def verify(self):
        from tools.train_shiny import verify_originals

        verify_originals(self.root, "minimap")

    def write_labels(self, x):
        for split, row in self.rows.items():
            row["boxes"] = json.dumps([[x, 0.55, 0.1, 0.1]])
            (self.dataset / "labels" / split / "one.txt").write_text(f"0 {x} 0.55 0.1 0.1\n", encoding="utf-8")
        with (self.root / "manifest.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=self.rows["train"].keys())
            writer.writeheader()
            writer.writerows(self.rows.values())

    def test_held_out_split_is_verified_and_isolated(self):
        self.verify()
        (self.dataset / "labels/test/one.txt").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Labels differ"):
            self.verify()
        for a, b in (("train", "val"), ("train", "test"), ("val", "test")):
            for key in ("sha256", "group", "pixels"):
                with self.subTest(a=a, b=b, key=key):
                    original = self.rows[b][key]
                    self.rows[b][key] = self.rows[a][key]
                    self.write_labels(0.51)
                    with self.assertRaisesRegex(ValueError, f"Shared {key}"):
                        self.verify()
                    self.rows[b][key] = original

    def test_reject_unreviewed_test_path_and_unknown_split(self):
        path = self.dataset / "data.yaml"
        data = path.read_text(encoding="utf-8")
        path.write_text(data.replace("images/test", "images/train"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "images/test"):
            self.verify()
        path.write_text(data, encoding="utf-8")
        self.rows["test"]["split"] = "unknown"
        self.write_labels(0.51)
        with self.assertRaisesRegex(ValueError, "Unknown split"):
            self.verify()

    def test_fresh_reviewed_labels_are_used_even_for_same_length_edits(self):
        from tools.train_shiny import reviewed_views

        for x in (0.51, 0.54):
            self.write_labels(x)
            rows = list(reviewed_views(self.root, "minimap"))
            self.assertEqual(len(rows), 3)
            for row, _ in rows:
                self.assertEqual(json.loads(row["boxes"])[0][0], x)


class TestCropTraining(unittest.TestCase):
    def test_shared_classifier_excludes_held_out_groups_across_views(self):
        from src.image.shiny_appearance import Candidate
        from tools.train_shiny import mine

        root = Path(self.enterContext(TemporaryDirectory()))
        rows = [
            {"view": "minimap", "split": "test", "group": "flight", "sha256": "a", "pixels": "1"},
            {"view": "field", "split": "train", "group": "flight", "sha256": "b", "pixels": "2"},
            {"view": "field", "split": "train", "group": "other", "sha256": "c", "pixels": "3"},
            {"view": "minimap", "split": "val", "group": "val", "sha256": "d", "pixels": "4"},
        ]
        with (root / "manifest.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

        def reviewed(_, view):
            for row in rows:
                if row["view"] == view:
                    yield dict(row, boxes="[]"), np.full((48, 48, 3), int(row["pixels"]), np.uint8)

        with (
            patch("tools.train_shiny.reviewed_views", side_effect=reviewed),
            patch("tools.train_shiny.candidates", return_value=([Candidate(20, 20, 0.6, False)], [])),
        ):
            crops, _, _, splits = mine(root, root)
        self.assertEqual(splits.tolist(), ["train", "val"])
        self.assertEqual(crops[:, 0, 0, 0].tolist(), [3, 4])

    def test_ambiguous_peaks_are_not_mined_as_negatives(self):
        from src.image.shiny_appearance import Candidate
        from tools.train_shiny import target_class

        peak = Candidate(10, 15, 0.52, False)
        for minimap, inner, outer in ((False, 6, 14), (True, 8, 18)):
            self.assertEqual(target_class(peak, [(10.5 + inner, 15.5)], minimap), 1)
            self.assertIsNone(target_class(peak, [(10.5 + outer, 15.5)], minimap))
            self.assertEqual(target_class(peak, [(10.5 + outer + 1, 15.5)], minimap), 0)
            self.assertEqual(target_class(peak, [], minimap), 0)

    def test_augmentations_keep_original_crops_and_evaluation_splits_untouched(self):
        from tools.train_shiny import samples

        images = np.full((12, 33, 33, 3), 74, np.uint8)
        images[6:] = 189
        labels = np.array([1, 1, 0, 0, 0, 0] * 2)
        minimap = np.array([False, True] * 6)
        data = (images, labels, minimap, np.array(["train"] * 6 + ["val"] * 6))
        original = images.copy()
        first = samples(data, "train", 10, 946)
        second = samples(data, "train", 10, 946)
        for result, duplicate in zip(first, second, strict=True):
            np.testing.assert_array_equal(result, duplicate)
            self.assertFalse(np.all(result == 74))
        np.testing.assert_array_equal(images, original)
        images[6:] = 17
        changed = samples(data, "train", 10, 946)
        for result, duplicate in zip(first, changed, strict=True):
            np.testing.assert_array_equal(result, duplicate)
