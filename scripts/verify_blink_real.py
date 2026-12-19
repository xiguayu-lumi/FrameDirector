#!/usr/bin/env python3
"""Verify real open-eye and closed-eye photos through MediaPipe and HTTP."""

from __future__ import annotations

import hashlib
from io import BytesIO
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from fastapi.testclient import TestClient
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _assert_valid_boxes(
    boxes: list[dict[str, Any]],
    width: int,
    height: int,
) -> None:
    assert boxes, "closed-eye photo did not produce any red-box coordinates"
    for box in boxes:
        x, y = float(box["x"]), float(box["y"])
        box_width, box_height = float(box["width"]), float(box["height"])
        assert (
            0 <= x < 1
            and 0 <= y < 1
            and box_width > 0
            and box_height > 0
            and x + box_width <= 1.0001
            and y + box_height <= 1.0001
        ), f"normalized box is outside the image: {box}"
        left, top = int(x * width), int(y * height)
        right = int((x + box_width) * width)
        bottom = int((y + box_height) * height)
        assert 0 <= left < right <= width, f"invalid horizontal box: {box}"
        assert 0 <= top < bottom <= height, f"invalid vertical box: {box}"


def main() -> int:
    if len(sys.argv) != 3:
        print(
            "Usage: python scripts/verify_blink_real.py <open_img> <blink_img>",
            file=sys.stderr,
        )
        return 2
    open_image, blink_image = (Path(value).expanduser().resolve() for value in sys.argv[1:])
    for path in (open_image, blink_image):
        if not path.is_file():
            print(f"Image not found: {path}", file=sys.stderr)
            return 2

    saved_environment = {
        key: os.environ.get(key)
        for key in (
            "FRAMEDIRECTOR_DB",
            "FRAMEDIRECTOR_WORK_DIR",
            "FRAMEDIRECTOR_INCOMING_DIR",
        )
    }
    with tempfile.TemporaryDirectory(prefix="framedirector-blink-") as temp_dir:
        temp = Path(temp_dir)
        os.environ["FRAMEDIRECTOR_DB"] = str(temp / "verify.sqlite3")
        os.environ["FRAMEDIRECTOR_WORK_DIR"] = str(temp / "work")
        os.environ["FRAMEDIRECTOR_INCOMING_DIR"] = str(temp / "incoming")
        try:
            from backend import main as api
            from backend.pipeline.core import fast_analyze, detect_blinks
            from backend.storage.db import database, initialize
            from backend.storage.state_machine import record_received

            initialize()
            open_result = detect_blinks(open_image)
            assert open_result.get("status") == "available", open_result
            assert len(open_result.get("faces", [])) > 0, (
                "open-eye sample must contain at least one detected face"
            )

            blink_analysis = fast_analyze(blink_image, include_faces=True)
            face_result = blink_analysis["face_detection"]
            assert face_result.get("status") == "available", face_result
            assert len(face_result.get("faces", [])) > 0, (
                "closed-eye sample must contain at least one detected face"
            )
            assert "closed_eyes" in blink_analysis["reasons"], blink_analysis["reasons"]
            with Image.open(blink_image) as opened:
                oriented = ImageOps.exif_transpose(opened)
                width, height = oriented.size
            boxes = face_result.get("closed_eye_boxes", [])
            _assert_valid_boxes(boxes, width, height)

            digest = hashlib.sha1(blink_image.read_bytes()).hexdigest()
            photo_id, _created = record_received(digest, str(blink_image))
            with database() as connection:
                connection.execute(
                    "UPDATE photos SET normalized_path=? WHERE id=?",
                    (str(blink_image), photo_id),
                )
            with TestClient(api.app) as client:
                response = client.post(f"/api/photos/{photo_id}/blink-report")
                assert response.status_code == 200, response.text
                report = response.json()
                assert report.get("thumbnail_url"), report
                image_response = client.get(report["thumbnail_url"])
                assert image_response.status_code == 200, (
                    report["thumbnail_url"],
                    image_response.status_code,
                )
                assert image_response.headers.get("content-type", "").startswith("image/")
                with Image.open(BytesIO(image_response.content)) as annotated:
                    pixels = np.asarray(annotated.convert("RGB"))
                red_pixels = int(np.count_nonzero(
                    (pixels[:, :, 0] > 180)
                    & (pixels[:, :, 0] > pixels[:, :, 1] * 1.5)
                    & (pixels[:, :, 0] > pixels[:, :, 2] * 1.5)
                ))
                assert red_pixels > 0, "annotated image does not contain red box pixels"

            print(json.dumps({
                "ok": True,
                "open_faces": len(open_result["faces"]),
                "blink_faces": len(face_result["faces"]),
                "closed_eye_boxes": boxes,
                "thumbnail_url": report["thumbnail_url"],
                "thumbnail_http_status": image_response.status_code,
                "red_annotation_pixels": red_pixels,
            }, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(
                json.dumps({
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }, ensure_ascii=False),
                file=sys.stderr,
            )
            return 1
        finally:
            for key, value in saved_environment.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    raise SystemExit(main())
