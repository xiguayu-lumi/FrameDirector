"""Pixel-based normalization, local analysis, safe rescue, and XMP export."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = PROJECT_ROOT / "models" / "face_landmarker.task"
MAX_SIDE = 1600
BLINK_THRESHOLD = 0.55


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
    pixels = gray.tobytes()
    width, height = gray.size
    total = total_sq = count = 0
    if width >= 3 and height >= 3:
        for y in range(1, height - 1):
            row = y * width
            for x in range(1, width - 1):
                i = row + x
                lap = 4 * pixels[i] - pixels[i - 1] - pixels[i + 1] - pixels[i - width] - pixels[i + width]
                total += lap
                total_sq += lap * lap
                count += 1
    mean_lap = total / count if count else 0.0
    variance = max(0.0, total_sq / count - mean_lap * mean_lap) if count else 0.0
    return {
        "width": image.width,
        "height": image.height,
        "mean_luminance": round(stats.mean[0], 3),
        "dark_fraction": round(sum(histogram[:12]) / (width * height), 5),
        "bright_fraction": round(sum(histogram[244:]) / (width * height), 5),
        "laplacian_variance": round(variance, 4),
        "sample_size": [width, height],
    }


def _face_result(path: Path) -> dict[str, Any]:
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
            rgb = _rgb_copy(opened)
        import numpy as np

        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(rgb))
        options = vision.FaceLandmarkerOptions(
            base_options=python.BaseOptions(model_asset_path=str(MODEL_PATH)),
            running_mode=vision.RunningMode.IMAGE,
            num_faces=100,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=False,
        )
        with vision.FaceLandmarker.create_from_options(options) as landmarker:
            result = landmarker.detect(mp_image)
        faces = []
        closed = []
        for index, landmarks in enumerate(result.face_landmarks or []):
            points = [(point.x, point.y) for point in landmarks]
            xs, ys = [p[0] for p in points], [p[1] for p in points]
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
            face = {
                "index": index,
                "box": box,
                "eyeBlinkLeft": left,
                "eyeBlinkRight": right,
                "closed": left is not None and right is not None
                and max(left, right) >= BLINK_THRESHOLD,
            }
            faces.append(face)
            if face["closed"]:
                closed.append(box)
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
    metrics = image_metrics(path)
    faces = _face_result(path) if include_faces else {
        "status": "pending",
        "faces": [],
        "closed_eye_boxes": [],
    }
    reasons: list[str] = []
    if metrics["mean_luminance"] <= 3 or metrics["dark_fraction"] >= 0.995:
        reasons.append("black_frame")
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
    improved = bool(after >= float(before) * 1.05)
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
        "REJECT": 1,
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
  <rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmp:Rating="{stars}" photoshop:Label="{label}">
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
