"""Pixel-based normalization, local analysis, safe rescue, and XMP export."""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = PROJECT_ROOT / "models" / "face_landmarker.task"
MAX_SIDE = 1600
BLINK_THRESHOLD = 0.55
# Natural high-frequency texture (Laplacian variance) ceiling for a pure
# digital screenshot. Real camera photos carry sensor noise and scene detail
# that push this metric well above this bound even in dark scenes.
SCREENSHOT_MAX_NATURAL_VARIANCE = 900.0
from concurrent.futures import ThreadPoolExecutor

_FACE_WORKERS = max(1,min(8,int(os.getenv("FACE_WORKERS","3"))))
_FACE_POOL = ThreadPoolExecutor(max_workers=_FACE_WORKERS,thread_name_prefix="face")
_LOCAL = threading.local()
FACE_STATUS = {"capacity":_FACE_WORKERS,"instances":0,"status":"cold"}


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _register_heif() -> str:
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        return "available"
    except ImportError:
        return "dependency_missing"


def validate_image(source: Path) -> dict[str, Any]:
    heif_status = _register_heif()
    suffix = source.suffix.lower()
    is_heif = suffix in {".heic", ".heif"}
    if is_heif and heif_status != "available":
        raise ValueError("heif_decoder_unavailable:pillow-heif wheel is not installed")
    try:
        with Image.open(source) as opened:
            image_format = opened.format
            if image_format not in {"JPEG", "PNG", "WEBP", "TIFF", "BMP", "HEIF", "AVIF"}:
                raise ValueError(f"unsupported_format:{image_format}")
            opened.verify()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"decode_failed:{type(exc).__name__}:{exc}") from exc
    return {"format": image_format, "heif_decoder": heif_status}


def _rgb_copy(image: Image.Image) -> Image.Image:
    oriented = ImageOps.exif_transpose(image)
    if "A" in oriented.getbands():
        rgba = oriented.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return oriented.convert("RGB")


def normalize_image(source: Path, destination: Path) -> dict[str, Any]:
    heif_status = _register_heif()
    with Image.open(source) as opened:
        if getattr(opened, "n_frames", 1) != 1:
            raise ValueError("animated_image_unsupported")
        image = _rgb_copy(opened)
        original_size = list(image.size)
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        destination.parent.mkdir(parents=True, exist_ok=True)
        suffix = ".jpg"
        fd, temporary_name = tempfile.mkstemp(
            prefix=".normalized-", suffix=suffix, dir=destination.parent
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            image.save(temporary, format="JPEG", quality=94, optimize=True)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        exif = opened.getexif()
        capture = exif.get(36867) or exif.get(306)
        capture_time = None
        if isinstance(capture, str):
            try:
                capture_time = datetime.strptime(capture, "%Y:%m:%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                ).isoformat()
            except ValueError:
                capture_time = None
    return {
        "original_dimensions": original_size,
        "normalized_dimensions": list(image.size),
        "normalized_format": "JPEG",
        "heif_decoder": heif_status,
        "capture_time": capture_time,
        "source_sha1": sha1_file(source),
        "source_modified": False,
    }


def image_metrics(path: Path) -> dict[str, Any]:
    with Image.open(path) as opened:
        image = opened.convert("RGB")
        small = image.copy()
        small.thumbnail((640, 640), Image.Resampling.LANCZOS)
    gray = small.convert("L")
    stats = ImageStat.Stat(gray)
    histogram = gray.histogram()
    import numpy as np
    width,height=gray.size
    pixels=np.asarray(gray,dtype=np.int16)
    # Same four-neighbour stencil, excluding the one-pixel border.
    lap=(4*pixels[1:-1,1:-1] - pixels[1:-1,:-2] - pixels[1:-1,2:]
         -pixels[:-2,1:-1] - pixels[2:,1:-1])
    variance=float(lap.var(dtype=np.float64)) if lap.size else 0.0

    screen_sample = image.copy()
    screen_sample.thumbnail((128, 128), Image.Resampling.LANCZOS)
    screen_gray = np.asarray(screen_sample.convert("L"), dtype=np.float32)
    row_variance = screen_gray.std(axis=1)
    top_end = max(1, int(len(row_variance) * 0.12))
    bottom_start = min(len(row_variance) - 1, int(len(row_variance) * 0.90))
    top_uniform = float(np.mean(row_variance[:top_end] <= 12))
    bottom_uniform = float(np.mean(row_variance[bottom_start:] <= 18))
    top_luminance = float(screen_gray[:top_end].mean())
    bottom_luminance = float(screen_gray[bottom_start:].mean())
    quantized = [
        (red >> 5, green >> 5, blue >> 5)
        for red, green, blue in screen_sample.resize((64, 64)).getdata()
    ]
    color_counts = Counter(quantized)
    color_total = len(quantized)
    dominant_color_fraction = color_counts.most_common(1)[0][1] / color_total
    color_entropy = -sum(
        (count / color_total) * math.log2(count / color_total)
        for count in color_counts.values()
    )
    natural_texture_low = variance < SCREENSHOT_MAX_NATURAL_VARIANCE
    screen_ui_bands = (
        natural_texture_low
        and top_uniform >= 0.55
        and bottom_uniform >= 0.35
        and top_luminance < 90
        and bottom_luminance < 100
        and abs(top_luminance - bottom_luminance) >= 5
    )
    solid_color_extreme = (
        natural_texture_low
        and dominant_color_fraction >= 0.65
        and color_entropy <= 1.5
    )
    return {
        "width": image.width,
        "height": image.height,
        "mean_luminance": round(stats.mean[0], 3),
        "dark_fraction": round(sum(histogram[:12]) / (width * height), 5),
        "bright_fraction": round(sum(histogram[244:]) / (width * height), 5),
        "laplacian_variance": round(variance, 4),
        "color_entropy_bits": round(color_entropy, 4),
        "dominant_color_fraction": round(dominant_color_fraction, 5),
        "top_edge_uniform_fraction": round(top_uniform, 5),
        "bottom_edge_uniform_fraction": round(bottom_uniform, 5),
        "screen_ui_bands": bool(screen_ui_bands),
        "solid_color_extreme": bool(solid_color_extreme),
        "screenshot_like": bool(screen_ui_bands or solid_color_extreme),
        "sample_size": [width, height],
    }


def _get_face_landmarker() -> Any:
    if hasattr(_LOCAL,"model"):
        return _LOCAL.model
    import mediapipe as mp
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision
    options = vision.FaceLandmarkerOptions(
        base_options=python.BaseOptions(model_asset_path=str(MODEL_PATH)),
        running_mode=vision.RunningMode.IMAGE,
        num_faces=12,
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=False,
        min_face_detection_confidence=0.30,
        min_face_presence_confidence=0.30,
    )
    _LOCAL.model = vision.FaceLandmarker.create_from_options(options)
    FACE_STATUS["instances"] += 1
    return _LOCAL.model


def _overlapping_tiles(
    image: Image.Image,
    columns: int,
    rows: int,
    overlap: float = 0.20,
) -> list[tuple[Image.Image, int, int]]:
    width, height = image.size
    tile_width = min(width, math.ceil(width / (columns - (columns - 1) * overlap)))
    tile_height = min(height, math.ceil(height / (rows - (rows - 1) * overlap)))
    x_positions = [
        round(index * (width - tile_width) / max(1, columns - 1))
        for index in range(columns)
    ]
    y_positions = [
        round(index * (height - tile_height) / max(1, rows - 1))
        for index in range(rows)
    ]
    return [
        (image.crop((x, y, x + tile_width, y + tile_height)), x, y)
        for y in y_positions
        for x in x_positions
    ]


def _box_iou(left: dict[str, float], right: dict[str, float]) -> float:
    x1 = max(left["x"], right["x"])
    y1 = max(left["y"], right["y"])
    x2 = min(left["x"] + left["width"], right["x"] + right["width"])
    y2 = min(left["y"] + left["height"], right["y"] + right["height"])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (
        left["width"] * left["height"]
        + right["width"] * right["height"]
        - intersection
    )
    return intersection / union if union > 0 else 0.0


def _looks_like_saturated_non_skin_object(
    image: Image.Image,
    box: dict[str, float],
) -> bool:
    import numpy as np

    left = max(0, int(box["x"] * image.width))
    top = max(0, int(box["y"] * image.height))
    right = min(image.width, math.ceil((box["x"] + box["width"]) * image.width))
    bottom = min(image.height, math.ceil((box["y"] + box["height"]) * image.height))
    if (right - left) * (bottom - top) < 400:
        return False

    patch = np.asarray(image.crop((left, top, right, bottom)), dtype=np.uint8)
    red = patch[:, :, 0].astype(np.int16)
    green = patch[:, :, 1].astype(np.int16)
    blue = patch[:, :, 2].astype(np.int16)
    maximum = np.maximum(np.maximum(red, green), blue)
    minimum = np.minimum(np.minimum(red, green), blue)
    saturation = (maximum - minimum).astype(np.float32) / np.maximum(maximum, 1)
    hue_yellow = (red >= green) & (green > blue) & ((red - blue) >= 25)
    saturated_yellow = hue_yellow & (saturation >= 0.62) & (maximum >= 90)
    yellow_material = (
        (np.minimum(red, green) > blue * 1.22)
        & (np.abs(red - green) < 65)
        & (maximum > 95)
        & (saturation >= 0.20)
    )
    skin_tone = (
        (red >= 60)
        & (green >= 35)
        & (blue >= 20)
        & (red > green)
        & (green > blue)
        & ((red - blue) >= 15)
        & (saturation >= 0.08)
        & (saturation <= 0.68)
    )
    yellow_fraction = float(yellow_material.mean())
    return (
        (
            float(saturated_yellow.mean()) >= 0.45
            and float(skin_tone.mean()) <= 0.015
        )
        or (
            box["width"] >= 0.45
            and box["height"] >= 0.65
            and yellow_fraction >= 0.30
        )
    )


def _merge_face_candidates(
    candidates: list[dict[str, Any]],
    image: Image.Image,
    original_size: tuple[int, int],
) -> list[dict[str, Any]]:
    width, height = image.size
    original_width, original_height = original_size
    candidates.sort(
        key=lambda face: face["box"]["width"] * face["box"]["height"],
        reverse=True,
    )
    kept: list[dict[str, Any]] = []
    for candidate in candidates:
        box = candidate["box"]
        if any(_box_iou(box, existing["box"]) > 0.35 for existing in kept):
            continue
        if _looks_like_saturated_non_skin_object(image, box):
            continue
        original_box = {
            "x": round(box["x"] * width / original_width, 5),
            "y": round(box["y"] * height / original_height, 5),
            "width": round(box["width"] * width / original_width, 5),
            "height": round(box["height"] * height / original_height, 5),
        }
        kept.append({**candidate, "original_box": original_box})
    return kept


def warm_face_landmarker() -> str:
    barrier = threading.Barrier(_FACE_WORKERS)
    def warm():
        barrier.wait(timeout=30)
        return _warm_one()
    results = list(_FACE_POOL.map(lambda _: warm(), range(_FACE_WORKERS)))
    FACE_STATUS["status"] = next((r for r in results if r!="available"),"available")
    return FACE_STATUS["status"]

def _warm_one() -> str:
    if not MODEL_PATH.is_file():
        return "model_missing"
    try:
        import mediapipe as mp
        import numpy as np
        landmarker = _get_face_landmarker()
        landmarker.detect(
                mp.Image(
                    image_format=mp.ImageFormat.SRGB,
                    data=np.zeros((8, 8, 3), dtype=np.uint8),
                )
            )
        return "available"
    except Exception as exc:
        return f"failed:{type(exc).__name__}"


def _face_result(path: Path) -> dict[str, Any]:
    return _FACE_POOL.submit(_detect_faces,path).result()

def _detect_faces(path: Path) -> dict[str, Any]:
    if not MODEL_PATH.is_file():
        return {"status": "model_missing", "faces": [], "closed_eye_boxes": []}
    try:
        import mediapipe as mp
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
    except Exception as exc:
        return {
            "status": "dependency_missing",
            "reason": f"{type(exc).__name__}: {exc}",
            "faces": [],
            "closed_eye_boxes": [],
        }
    try:
        with Image.open(path) as opened:
            original = _rgb_copy(opened)
        original_width, original_height = original.size
        work = original.copy()
        work.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        import numpy as np

        landmarker = _get_face_landmarker()
        work_width, work_height = work.size
        candidates: list[dict[str, Any]] = []

        def detect_region(
            region: Image.Image,
            x_offset: int,
            y_offset: int,
            *,
            target_side: int | None = None,
            allow_upscale: bool = False,
        ) -> int:
            region_width, region_height = region.size
            scale = (
                target_side / max(region_width, region_height)
                if target_side is not None
                else 1.0
            )
            if scale < 1.0 or (allow_upscale and scale > 1.0):
                detect_image = region.resize(
                    (round(region_width * scale), round(region_height * scale)),
                    Image.Resampling.LANCZOS,
                )
            else:
                detect_image = region
            mp_image = mp.Image(
                image_format=mp.ImageFormat.SRGB,
                data=np.asarray(detect_image),
            )
            result = landmarker.detect(mp_image)
            found = 0
            for index, landmarks in enumerate(result.face_landmarks or []):
                points = [
                    (
                        x_offset + point.x * region_width,
                        y_offset + point.y * region_height,
                    )
                    for point in landmarks
                ]
                xs, ys = [point[0] for point in points], [point[1] for point in points]
                x1, y1 = min(xs), min(ys)
                x2, y2 = max(xs), max(ys)
                box = {
                    "x": x1 / work_width,
                    "y": y1 / work_height,
                    "width": (x2 - x1) / work_width,
                    "height": (y2 - y1) / work_height,
                }
                blend = {
                    item.category_name: float(item.score)
                    for item in (
                        result.face_blendshapes[index]
                        if result.face_blendshapes
                        else []
                    )
                }
                left, right = blend.get("eyeBlinkLeft"), blend.get("eyeBlinkRight")
                candidates.append({
                    "box": box,
                    "eyeBlinkLeft": left,
                    "eyeBlinkRight": right,
                    "closed": left is not None
                    and right is not None
                    and max(left, right) >= BLINK_THRESHOLD,
                })
                found += 1
            return found

        initial_count = detect_region(work, 0, 0)
        wide_frame = work_width / max(1, work_height) >= 1.25
        if initial_count < 2 or wide_frame:
            for columns, rows in ((2, 2), (3, 2)):
                for tile, x_offset, y_offset in _overlapping_tiles(
                    work, columns, rows
                ):
                    detect_region(
                        tile,
                        x_offset,
                        y_offset,
                        target_side=1600,
                        allow_upscale=True,
                    )

        kept = _merge_face_candidates(
            candidates, work, (original_width, original_height)
        )
        if len(kept) < 2:
            try:
                import cv2

                cascade = cv2.CascadeClassifier(
                    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
                )
                gray = np.asarray(work.convert("L"))
                proposals = cascade.detectMultiScale(
                    gray,
                    scaleFactor=1.1,
                    minNeighbors=4,
                    minSize=(18, 18),
                    maxSize=(max(18, work_width // 3), max(18, work_height // 2)),
                )
                proposals = sorted(proposals, key=lambda item: (item[1], item[0]))
                for x, y, width, height in proposals[:12]:
                    crop_width, crop_height = round(width * 1.8), round(height * 1.8)
                    left = max(0, round(x + width / 2 - crop_width / 2))
                    top = max(0, round(y + height / 2 - crop_height / 2))
                    right = min(work_width, left + crop_width)
                    bottom = min(work_height, top + crop_height)
                    region = work.crop((left, top, right, bottom))
                    target_side = min(
                        1600,
                        max(region.size) * 1.8,
                    )
                    detect_region(
                        region,
                        left,
                        top,
                        target_side=round(target_side),
                        allow_upscale=True,
                    )
                kept = _merge_face_candidates(
                    candidates, work, (original_width, original_height)
                )
            except Exception as exc:
                import logging
                logging.warning('人脸候选区域补检失败 %s',type(exc).__name__)

        faces = []
        closed = []
        for index, candidate in enumerate(kept):
            face = {
                "index": index,
                "box": candidate["original_box"],
                "eyeBlinkLeft": candidate["eyeBlinkLeft"],
                "eyeBlinkRight": candidate["eyeBlinkRight"],
                "closed": candidate["closed"],
            }
            faces.append(face)
            if face["closed"]:
                closed.append(face["box"])
        return {"status": "available", "faces": faces, "closed_eye_boxes": closed}
    except Exception as exc:
        return {
            "status": "inference_failed",
            "reason": f"{type(exc).__name__}: {exc}",
            "faces": [],
            "closed_eye_boxes": [],
        }


def _dhash(path: Path) -> int:
    with Image.open(path) as image:
        gray = ImageOps.exif_transpose(image).convert("L").resize((9, 8))
        pixels = list(gray.getdata())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return value


def fast_analyze(path: Path, *, include_faces: bool = True) -> dict[str, Any]:
    detection = _FACE_POOL.submit(_detect_faces,path) if include_faces else None
    metrics = image_metrics(path)
    faces = detection.result() if detection else {
        "status": "pending",
        "faces": [],
        "closed_eye_boxes": [],
    }
    reasons: list[str] = []
    if metrics["mean_luminance"] <= 3 or metrics["dark_fraction"] >= 0.995:
        reasons.append("black_frame")
        classification = "OFF_TOPIC"
    elif metrics["screenshot_like"]:
        reasons.append(
            "mobile_screenshot_pattern"
            if metrics["screen_ui_bands"]
            else "extreme_color_histogram"
        )
        classification = "OFF_TOPIC"
    elif metrics["laplacian_variance"] < 2:
        reasons.append("severe_blur")
        classification = "RESHOOT"
    elif metrics["dark_fraction"] >= 0.9:
        reasons.append("underexposed")
        classification = "RESCUE"
    elif metrics["bright_fraction"] >= 0.95:
        reasons.append("severe_overexposure")
        classification = "RESHOOT"
    else:
        classification = "UNKNOWN"
    if faces["status"] == "available" and faces["closed_eye_boxes"]:
        reasons.append("closed_eyes")
    if faces["status"] != "available":
        reasons.append(f"blink_detector_{faces['status']}")
    try:
        image_hash = _dhash(path)
        duplicate_hint = f"{image_hash:016x}"
    except Exception:
        duplicate_hint = None
    return {
        "classification": classification,
        "reasons": reasons,
        "metrics": metrics,
        "face_detection": faces,
        "duplicate_hint": duplicate_hint,
        "scoring": "local_pixel_rules",
    }


def submit_blinks(path: Path):
    # Keep detailed tiled scans off the default executor used by uploads.
    return _FACE_POOL.submit(_detect_faces,path)


def detect_blinks(path: Path) -> dict[str, Any]:
    return _face_result(path)


def rescue_preview(source: Path, destination: Path) -> dict[str, Any]:
    import cv2
    import numpy as np

    if destination.resolve() == source.resolve():
        raise ValueError("preview_destination_is_source")
    if destination.exists():
        return {
            "rescued": False,
            "reason": "output_conflict",
            "source_modified": False,
            "preview_path": None,
        }
    source_metrics = image_metrics(source)
    if (
        source_metrics["mean_luminance"] <= 5
        or source_metrics["bright_fraction"] >= 0.85
        or source_metrics["laplacian_variance"] < 2
    ):
        return {
            "rescued": False,
            "reason": "quality_gate_rejected",
            "source_metrics": source_metrics,
            "preview_path": None,
        }
    with Image.open(source) as opened:
        rgb = np.asarray(opened.convert("RGB"))
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    before = cv2.Laplacian(l_channel, cv2.CV_64F).var()
    before_luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    before_dark_fraction = float(np.mean(before_luma <= 12))
    before_bright_fraction = float(np.mean(before_luma >= 244))
    clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8))
    l_after = clahe.apply(l_channel)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    saturated_fraction = float(np.mean((hsv[:, :, 1] > 220) & (hsv[:, :, 2] > 100)))
    white_balance_skipped = saturated_fraction >= 0.08
    if not white_balance_skipped:
        for channel in (a_channel, b_channel):
            average = float(np.mean(channel))
            delta = max(-8.0, min(8.0, 128.0 - average))
            channel[:] = np.clip(channel.astype(np.float32) + delta, 0, 255).astype(np.uint8)
    output_lab = cv2.merge((l_after, a_channel, b_channel))
    adjusted = cv2.cvtColor(output_lab, cv2.COLOR_LAB2RGB)
    after = cv2.Laplacian(l_after, cv2.CV_64F).var()
    after_luma = cv2.cvtColor(adjusted, cv2.COLOR_RGB2GRAY)
    after_dark_fraction = float(np.mean(after_luma <= 12))
    after_bright_fraction = float(np.mean(after_luma >= 244))
    sharpness_improved = after >= float(before) * 1.05
    brightness_improved = (
        after_dark_fraction < before_dark_fraction
        and after_bright_fraction <= before_bright_fraction
    )
    improved = bool(sharpness_improved and brightness_improved)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if improved:
        fd, name = tempfile.mkstemp(prefix=".preview-", suffix=".jpg", dir=destination.parent)
        os.close(fd)
        temp = Path(name)
        try:
            Image.fromarray(adjusted).save(temp, format="JPEG", quality=92, optimize=True)
            try:
                os.link(temp, destination)
            except FileExistsError:
                return {
                    "rescued": False,
                    "reason": "output_conflict",
                    "source_modified": False,
                    "preview_path": None,
                }
        finally:
            temp.unlink(missing_ok=True)
    return {
        "rescued": improved,
        "reason": None if improved else "critic_gate_no_improvement",
        "preview_path": str(destination) if improved else None,
        "white_balance_skipped": white_balance_skipped,
        "saturated_fraction": round(saturated_fraction, 5),
        "critic": {
            "attempts": 1,
            "sharpness_before": round(float(before), 5),
            "sharpness_after": round(float(after), 5),
            "minimum_relative_gain": 0.05,
            "dark_fraction_before": round(before_dark_fraction, 5),
            "dark_fraction_after": round(after_dark_fraction, 5),
            "bright_fraction_before": round(before_bright_fraction, 5),
            "bright_fraction_after": round(after_bright_fraction, 5),
            "sharpness_passed": bool(sharpness_improved),
            "brightness_passed": bool(brightness_improved),
            "passed": improved,
            "rollback": not improved,
        },
        "source_modified": False,
    }


def export_xmp(
    image_path: Path,
    *,
    classification: str,
    stage_id: str | None,
    must_haves: list[str],
) -> Path:
    stars = {
        "KEEP": 5,
        "RESCUE": 3,
        "RESHOOT": 2,
        "REJECT": 0,
        "AGENDA_OUT": 0,
        "OFF_TOPIC": 0,
        "UNKNOWN": 0,
    }.get(classification, 0)
    colors = ("Red", "Yellow", "Green", "Blue", "Purple")
    label = colors[hashlib.sha1(stage_id.encode("utf-8")).digest()[0] % len(colors)] if stage_id else "None"
    keywords = "".join(
        f"<rdf:li>{_xml_escape(item)}</rdf:li>" for item in must_haves
    )
    xmp = f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmp:Rating="{stars}" xmp:Label="{label}">
   <dc:subject><rdf:Bag>{keywords}</rdf:Bag></dc:subject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""
    sidecar = image_path.with_suffix(".xmp")
    sidecar.write_text(xmp, encoding="utf-8")
    return sidecar


def _xml_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")
