# -*- coding: utf-8 -*-
"""Compare pre-upgrade (single full-frame pass) vs post-upgrade (tiled multi-scale)
MediaPipe face detection on the 10 HackFlows live images, reporting face counts
and per-image latency. Read-only benchmark; does not modify images."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import mediapipe as mp  # noqa: E402
from mediapipe.tasks import python  # noqa: E402
from mediapipe.tasks.python import vision  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from backend.pipeline.core import (  # noqa: E402
    MODEL_PATH,
    MAX_SIDE,
    _get_face_landmarker,
    _rgb_copy,
    _face_result,
    warm_face_landmarker,
)

TARGETS = [
    "HF_015.jpg",
    "HF_024.jpg",
    "HF_028.jpg",
    "HF_034.jpg",
    "HF_038.jpg",
    "HF_041.jpg",
    "HF_054.jpg",
    "HF_059.jpg",
    "HF_061.jpg",
    "HF_065.jpg",
]
RAW_DIR = ROOT / "data" / "hackflows_live" / "raw"


def _build_legacy_landmarker():
    options = vision.FaceLandmarkerOptions(
        base_options=python.BaseOptions(model_asset_path=str(MODEL_PATH)),
        running_mode=vision.RunningMode.IMAGE,
        num_faces=100,
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=False,
    )
    return vision.FaceLandmarker.create_from_options(options)


def legacy_single_pass(path: Path, landmarker) -> dict:
    """Reproduce the pre-upgrade full-frame single-pass detection."""
    with Image.open(path) as opened:
        rgb = _rgb_copy(opened)
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(rgb))
    result = landmarker.detect(mp_image)
    faces = []
    closed = []
    for index, landmarks in enumerate(result.face_landmarks or []):
        points = [(p.x, p.y) for p in landmarks]
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        box = {
            "x": round(min(xs), 5),
            "y": round(min(ys), 5),
            "width": round(max(xs) - min(xs), 5),
            "height": round(max(ys) - min(ys), 5),
        }
        blend = {
            item.category_name: float(item.score)
            for item in (result.face_blendshapes[index] if result.face_blendshapes else [])
        }
        left = blend.get("eyeBlinkLeft")
        right = blend.get("eyeBlinkRight")
        faces.append({
            "index": index,
            "box": box,
            "closed": left is not None and right is not None and max(left, right) >= 0.55,
        })
        if faces[-1]["closed"]:
            closed.append(box)
    return {"faces": faces, "closed_eye_boxes": closed}


def main() -> int:
    if not MODEL_PATH.is_file():
        print(json.dumps({"error": "model_missing"}, ensure_ascii=False))
        return 1

    missing = [name for name in TARGETS if not (RAW_DIR / name).is_file()]
    if missing:
        print(json.dumps({"error": "missing_targets", "targets": missing}, ensure_ascii=False))
        return 1

    # Warm the upgraded (cached) detector and a standalone legacy detector.
    warm_status = warm_face_landmarker()
    upgraded_landmarker = _get_face_landmarker()
    legacy_landmarker = _build_legacy_landmarker()
    # Warm both with a trivial image.
    blank = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.zeros((8, 8, 3), dtype=np.uint8))
    upgraded_landmarker.detect(blank)
    legacy_landmarker.detect(blank)

    rows = []
    for name in TARGETS:
        path = RAW_DIR / name
        # Legacy single-pass (isolates algorithm, model already loaded).
        t0 = time.perf_counter()
        legacy = legacy_single_pass(path, legacy_landmarker)
        legacy_seconds = time.perf_counter() - t0
        # Upgraded tiled multi-scale detection.
        t1 = time.perf_counter()
        upgraded = _face_result(path)
        upgraded_seconds = time.perf_counter() - t1
        rows.append({
            "image": name,
            "before_faces": len(legacy["faces"]),
            "before_closed_eye_boxes": len(legacy["closed_eye_boxes"]),
            "before_seconds": round(legacy_seconds, 3),
            "after_faces": len(upgraded.get("faces", [])),
            "after_closed_eye_boxes": len(upgraded.get("closed_eye_boxes", [])),
            "after_seconds": round(upgraded_seconds, 3),
            "after_status": upgraded.get("status"),
        })

    summary = {
        "warm_status": warm_status,
        "targets": len(rows),
        "after_max_seconds": round(max(r["after_seconds"] for r in rows), 3),
        "after_all_under_2s": all(r["after_seconds"] < 2.0 for r in rows),
        "rows": rows,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
