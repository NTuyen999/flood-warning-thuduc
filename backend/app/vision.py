"""Lightweight ONNX flood-photo classifier with safe model-missing fallback."""

from __future__ import annotations

import io
import json
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from . import config

ROOT = config.BACKEND_DIR.parent
DEFAULT_ONNX_PATH = ROOT / "ml" / "saved_models" / "flood_cls.onnx"
DEFAULT_CLASS_NAMES = ["none", "light", "heavy"]
INPUT_SIZE = (224, 224)
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(3, 1, 1)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(3, 1, 1)
VERIFIED_THRESHOLD = 0.60


def get_onnx_path() -> Path:
    return Path(os.getenv("FLOOD_CLS_ONNX_PATH", str(DEFAULT_ONNX_PATH)))


@lru_cache(maxsize=2)
def _load_session(path_str: str):
    import onnxruntime as ort

    sess = ort.InferenceSession(path_str, providers=["CPUExecutionProvider"])
    labels_path = Path(path_str).with_suffix(".labels.json")
    labels = DEFAULT_CLASS_NAMES
    if labels_path.is_file():
        loaded = json.loads(labels_path.read_text(encoding="utf-8"))
        if isinstance(loaded, list) and len(loaded) == 3:
            labels = [str(x) for x in loaded]
    return sess, labels


def _preprocess_image(data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(data)) as img:
        rgb = img.convert("RGB").resize(INPUT_SIZE, Image.Resampling.BILINEAR)
        arr = np.asarray(rgb, dtype=np.float32) / 255.0  # HWC
    chw = np.transpose(arr, (2, 0, 1))
    norm = (chw - IMAGENET_MEAN) / IMAGENET_STD
    return np.expand_dims(norm, axis=0).astype(np.float32)


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=-1, keepdims=True)
    exp = np.exp(shifted)
    return exp / np.sum(exp, axis=-1, keepdims=True)


def analyze_image_bytes(data: bytes) -> dict:
    """Classify a flood photo via ONNX Runtime, or return a safe fallback when missing."""
    model_path = get_onnx_path()
    if not model_path.is_file():
        return {
            "ai_flood_level": None,
            "ai_confidence": None,
            "ai_verified": False,
            "probabilities": None,
            "mode": "model_missing",
            "message": "Chưa có model flood_cls.onnx trong ml/saved_models/; chạy chế độ dự phòng an toàn.",
        }

    tensor = _preprocess_image(data)
    sess, labels = _load_session(str(model_path))
    input_name = sess.get_inputs()[0].name
    outputs = sess.run(None, {input_name: tensor})
    logits = np.asarray(outputs[0], dtype=np.float32).reshape(1, -1)
    probs = _softmax(logits)[0]
    best_idx = int(np.argmax(probs))
    best_label = labels[best_idx]
    confidence = round(float(probs[best_idx]), 4)
    return {
        "ai_flood_level": best_label,
        "ai_confidence": confidence,
        "ai_verified": confidence >= VERIFIED_THRESHOLD,
        "probabilities": {lbl: round(float(probs[i]), 4) for i, lbl in enumerate(labels)},
        "mode": "onnx",
        "model_path": str(model_path),
    }
