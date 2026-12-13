"""Optional single-frame minimap fallback for shiny hunting routes."""

from threading import Lock

import cv2
import numpy as np
from ok import Logger

from src.image.shiny_detector import REVIEW_MODEL, ShinyBadge
from src.image.shiny_views import MAP_SIZE, ShinyLayout

MODEL = REVIEW_MODEL.with_name("minimap.onnx")
MIN_SCORE = 0.60
# Reserve the usual 25 x 27 badge's half-diagonal in the normalized 256 px view.
MAP_RADIUS = 94
MAX_CENTER_RADIUS = MAP_RADIUS - 18
logger = Logger.get_logger(__name__)


def _overexposed(image, x, y, w, h):
    # A bright pulse can hide the whole body, leaving just the golden ring.
    core = image[round(y + 0.28 * h) : round(y + 0.68 * h), round(x + 0.29 * w) : round(x + 0.65 * w)]
    if not core.size:
        return False
    b, g, r = core.astype(np.int16).transpose(2, 0, 1)
    return ((r > 180) & (g > 150) & (b > 120) & (r > b + 12)).mean() >= 0.60


def _badges(layout, image, rows):
    boxes, scores = [], []
    for x, y, right, bottom, score, _ in rows[rows[:, 4] >= MIN_SCORE].tolist():
        x, y = max(0, x), max(0, y)
        w, h = min(MAP_SIZE, right) - x, min(MAP_SIZE, bottom) - y
        if w <= 0 or h <= 0:
            continue
        # Reject the rim before NMS so a background hit cannot hide a valid badge.
        dx, dy = abs(x + w / 2 - 128), abs(y + h / 2 - 123)
        if dx**2 + dy**2 > MAX_CENTER_RADIUS**2:
            continue
        # The farthest corner tests all four edges, including oversized predictions.
        if (dx + w / 2) ** 2 + (dy + h / 2) ** 2 > MAP_RADIUS**2:
            continue
        boxes.append((x, y, w, h))
        scores.append(score)
    if not boxes:
        return
    sx, sy, ox, oy = layout.to_reference(True)
    for i in np.asarray(cv2.dnn.NMSBoxes(boxes, scores, 0.0, 0.45)).reshape(-1):
        x, y, w, h = boxes[int(i)]
        score = scores[int(i)]
        if score < 0.80 and _overexposed(image, x, y, w, h):
            continue
        yield ShinyBadge(x * sx + ox, y * sy + oy, w * sx, h * sy, score, True)


class MinimapSupplement:
    """One lazy CPU request per opted-in scheduler. A failure disables only this fallback."""

    def __init__(self):
        self._lock = Lock()
        self._request = None
        self._failed = False

    def _predict(self, image):
        if self._request is None:
            from openvino import Core

            core = Core()
            model = core.read_model(MODEL.read_bytes())
            compiled = core.compile_model(
                model,
                "CPU",
                {"PERFORMANCE_HINT": "LATENCY", "INFERENCE_NUM_THREADS": 3, "INFERENCE_PRECISION_HINT": "f32"},
            )
            self._request = compiled.create_infer_request()
        blob = cv2.dnn.blobFromImage(image, 1 / 255, swapRB=True)
        output = self._request.infer([blob])[0]
        if output.shape != (1, 64, 6) or not np.isfinite(output).all():
            raise ValueError("Invalid minimap detections")
        return output[0]

    def badges(self, frame: np.ndarray | None) -> tuple[ShinyBadge, ...]:
        if frame is None or not frame.size:
            return ()
        with self._lock:
            if self._failed:
                return ()
            layout = ShinyLayout(frame.shape[1], frame.shape[0])
            try:
                image = layout.minimap_view(frame)
                return tuple(_badges(layout, image, self._predict(image)))
            except (ImportError, OSError, RuntimeError, ValueError, cv2.error) as exc:
                self._failed = True
                self._request = None
                logger.error(f"Shiny minimap supplement disabled for this route: {exc}")
                return ()
