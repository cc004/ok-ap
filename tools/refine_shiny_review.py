"""Fit a one-sided logit limit on frozen review features from training-only BGR crops."""

import argparse
from pathlib import Path

import numpy as np
from openvino import Core
from scipy.optimize import LinearConstraint, minimize

from src.image.shiny_detector import REVIEW_LOGIT


def fit_limit(positive, negative, weights, bias):
    """Fit upper = original - correction. Keep upper above original on positives."""
    scores = negative @ weights + bias
    # For correction = x @ delta + offset, enforce a 0.6 margin below the cutoff
    # on negatives and leave at least 0.5 of slack above the original on positives.
    rows = np.vstack((-negative, positive))
    rows = np.column_stack((rows, np.r_[-np.ones(len(negative)), np.ones(len(positive))]))
    limits = np.r_[REVIEW_LOGIT - 0.6 - scores, np.full(len(positive), -0.5)]
    penalty = np.eye(rows.shape[1])
    penalty[-1, -1] = 0.01
    delta = np.zeros(rows.shape[1])
    # Keep the optimizer's dense constraint matrix small, then verify every crop.
    active = np.arange(len(negative))
    for _ in range(30):
        result = minimize(
            lambda d: 0.5 * d @ penalty @ d,
            delta,
            jac=lambda d: penalty @ d,
            constraints=LinearConstraint(rows[active], -np.inf, limits[active]),
            method="SLSQP",
            options={"maxiter": 250, "ftol": 1e-8},
        )
        if not result.success:
            raise ValueError(f"Cannot separate reviewed crops: {result.message}")
        delta = result.x
        residual = rows @ delta - limits
        missed = np.flatnonzero(residual > 1e-6)
        if not len(missed):
            return weights - delta[:-1], bias - delta[-1]
        active = np.union1d(active, missed[np.argsort(residual[missed])[-40:]])
    raise ValueError("Unresolved review constraints")


def features(model, crops, weights, bias):
    if crops.dtype != np.uint8 or crops.shape[1:] != (33, 33, 3) or not len(crops):
        raise ValueError("Expected a nonempty array of 33x33 uint8 BGR crops")
    batch = np.zeros((64, 3, 33, 33), dtype=np.float32)
    embeddings = []
    for start in range(0, len(crops), len(batch)):
        images = crops[start : start + len(batch)]
        batch[: len(images)] = images.transpose(0, 3, 1, 2)
        batch[len(images) :].fill(0)
        outputs = model([batch])
        values = outputs[1].astype(float)
        np.testing.assert_allclose(values @ weights + bias, outputs[0][:, 0], rtol=1e-5, atol=5e-5)
        embeddings.append(values[: len(images)])
    return np.vstack(embeddings)


def refine(source: Path, samples: Path, output: Path):
    import onnx  # ty: ignore[import-not-found]
    from onnx import helper, numpy_helper  # ty: ignore[import-not-found]

    if output.resolve() in {source.resolve(), samples.resolve()}:
        raise ValueError("Export to a separate file")
    model = onnx.load(source)
    graph = model.graph
    head = graph.node[-1]
    if head.op_type != "Gemm" or head.output[0] != "logit":
        raise ValueError("Expected the original single Gemm review head")
    params = {p.name: numpy_helper.to_array(p) for p in graph.initializer}
    weights = params[head.input[1]].reshape(-1).astype(float)
    bias = float(params[head.input[2]].item())
    core = Core()
    net = core.read_model(source.read_bytes())
    net.reshape([64, 3, 33, 33])
    net.add_outputs([head.input[0]])
    compiled = core.compile_model(net, "CPU", {"INFERENCE_PRECISION_HINT": "f32", "INFERENCE_NUM_THREADS": 2})
    with np.load(samples, allow_pickle=False) as data:
        positive = features(compiled, data["positives"], weights, bias)
        negative = features(compiled, data["negatives"], weights, bias)
    w, b = fit_limit(positive, negative, weights, bias)
    # Check the exported precision before writing the graph.
    w = w.astype(np.float32)
    b = np.float32(b)
    if not (np.all(positive @ w + b >= positive @ weights + bias) and np.all(negative @ w + b < REVIEW_LOGIT)):
        raise ValueError("Float32 conversion violated review constraints")
    head.output[0] = "base_logit"
    graph.initializer.extend(
        [
            numpy_helper.from_array(w[None], name="limit.weight"),
            numpy_helper.from_array(np.array([b]), name="limit.bias"),
        ]
    )
    graph.node.extend(
        [
            helper.make_node("Gemm", [head.input[0], "limit.weight", "limit.bias"], ["limit_logit"], transB=1),
            helper.make_node("Min", ["base_logit", "limit_logit"], ["logit"]),
        ]
    )
    onnx.checker.check_model(model)
    onnx.save(model, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Unmodified review.onnx from tools.train_shiny")
    parser.add_argument("samples", type=Path, help="Training NPZ with positives and negatives, both N x 33 x 33 x 3")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    refine(args.source, args.samples, args.output)
