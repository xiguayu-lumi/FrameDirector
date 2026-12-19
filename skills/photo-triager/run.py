#!/usr/bin/env python3
"""Measure local image characteristics without a learned model."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


SKILL = "photo-triager"
MAX_ANALYSIS_SIDE = 640


class SkillError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SkillError("ARGUMENT_ERROR", message)


def emit(value: dict[str, Any]) -> None:
    output = (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(output.decode("utf-8"))
    else:
        stream.write(output)


def read_payload(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {}
    try:
        stream = getattr(sys.stdin, "buffer", None)
        raw = stream.read().decode("utf-8-sig") if stream is not None else sys.stdin.read()
    except UnicodeDecodeError as exc:
        raise SkillError("INVALID_ENCODING", "stdin JSON must be encoded as UTF-8.") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", f"stdin is not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "JSON stdin must contain one object.")
    return value


def read_json_file(path_value: Any) -> dict[str, Any]:
    """Read one JSON object from a UTF-8 file (survives PowerShell 5.1 pipe encoding)."""
    if not isinstance(path_value, str) or not path_value.strip():
        raise SkillError("INVALID_INPUT", "json_file must be a nonempty file path.")
    path = Path(path_value).expanduser()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SkillError("JSON_FILE_READ_FAILED", f"Cannot read JSON file: {exc}") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", f"json_file is not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "json_file must contain one JSON object.")
    return value


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def analysis_image(image: Any, image_module: Any, image_ops: Any) -> Any:
    oriented = image_ops.exif_transpose(image)
    if "A" in oriented.getbands():
        rgba = oriented.convert("RGBA")
        background = image_module.new("RGBA", rgba.size, (255, 255, 255, 255))
        return image_module.alpha_composite(background, rgba).convert("RGB")
    return oriented.convert("RGB")


def laplacian_variance(gray: Any) -> float:
    width, height = gray.size
    if width < 3 or height < 3:
        return 0.0
    pixels = gray.tobytes()
    total = 0
    total_squared = 0
    count = 0
    for y in range(1, height - 1):
        row = y * width
        for x in range(1, width - 1):
            index = row + x
            value = (
                4 * pixels[index]
                - pixels[index - 1]
                - pixels[index + 1]
                - pixels[index - width]
                - pixels[index + width]
            )
            total += value
            total_squared += value * value
            count += 1
    mean = total / count
    return max(0.0, total_squared / count - mean * mean)


def measure(path: Path) -> dict[str, Any]:
    try:
        from PIL import Image, ImageOps, ImageStat
    except ImportError as exc:
        raise SkillError(
            "DEPENDENCY_MISSING",
            "Photo analysis requires Pillow. Install the project image dependency and retry.",
            {"cv_status": "failed", "model_status": "not_configured", "dependency": "Pillow"},
        ) from exc
    if path.suffix.casefold() in {".heic", ".heif"}:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise SkillError(
                "DEPENDENCY_MISSING",
                "HEIC decoding requires the pillow-heif wheel.",
                {
                    "cv_status": "failed",
                    "model_status": "not_configured",
                    "decoder": "pillow-heif",
                    "decoder_status": "not_installed",
                },
            ) from exc
    try:
        with Image.open(path) as source:
            oriented = analysis_image(source, Image, ImageOps)
            width, height = oriented.size
            if width < 1 or height < 1:
                raise SkillError("INVALID_IMAGE", "Image has an empty pixel dimension.")
            sample = oriented.copy()
            sample.thumbnail((MAX_ANALYSIS_SIDE, MAX_ANALYSIS_SIDE), Image.Resampling.LANCZOS)
    except SkillError:
        raise
    except Exception as exc:
        raise SkillError(
            "IMAGE_READ_FAILED",
            f"Cannot decode image: {exc}",
            {"cv_status": "failed", "model_status": "not_configured"},
        ) from exc

    gray = sample.convert("L")
    histogram = gray.histogram()
    pixels = width * height
    sample_pixels = gray.width * gray.height
    stats = ImageStat.Stat(gray)
    return {
        "dimensions": {"width": width, "height": height},
        "metrics": {
            "mean_luminance_0_255": round(stats.mean[0], 4),
            "luminance_stddev_0_255": round(stats.stddev[0], 4),
            "pixels_below_luminance_16": sum(histogram[:16]),
            "pixels_above_luminance_239": sum(histogram[240:]),
            "exposure_sample_pixels": sample_pixels,
            "exposure_population_pixels": pixels,
            "laplacian_variance": round(laplacian_variance(gray), 6),
            "laplacian_sample_size": {"width": gray.width, "height": gray.height},
            "definitions": {
                "luminance": "Pillow 8-bit grayscale conversion after EXIF orientation.",
                "clipped_dark": "Sampled grayscale values below 16/255.",
                "clipped_bright": "Sampled grayscale values above 239/255.",
                "laplacian_variance": "Population variance of the four-neighbor discrete grayscale Laplacian; higher values indicate more local edge variation, not a semantic quality score.",
            },
        },
        "model": {
            "status": "not_configured",
            "reason": "No learned image model is configured; only local CV measurements were computed.",
            "failure": None,
        },
    }


def run(image_value: Any) -> dict[str, Any]:
    if not isinstance(image_value, str) or not image_value.strip():
        raise SkillError(
            "INVALID_INPUT",
            "image must be a nonempty local file path.",
            {"cv_status": "failed", "model_status": "not_configured"},
        )
    path = Path(image_value).expanduser()
    if not path.is_file():
        raise SkillError(
            "IMAGE_NOT_FOUND",
            f"Image file does not exist: {path}",
            {"cv_status": "failed", "model_status": "not_configured"},
        )
    try:
        result = measure(path)
        digest = sha256_file(path)
    except SkillError:
        raise
    except OSError as exc:
        raise SkillError(
            "IMAGE_READ_FAILED",
            f"Cannot read image: {exc}",
            {"cv_status": "failed", "model_status": "not_configured"},
        ) from exc
    return {
        "image": str(path.resolve()),
        "sha256": digest,
        "cv_status": "complete",
        **result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--json-stdin", action="store_true", help="Read one JSON object from stdin.")
    parser.add_argument("--json-file", dest="json_file", help="Read one UTF-8 JSON object from a file.")
    parser.add_argument("--image")
    try:
        args = parser.parse_args(argv)
        payload: dict[str, Any] = {}
        if args.json_file:
            payload.update(read_json_file(args.json_file))
        if args.json_stdin:
            payload.update(read_payload(args.json_stdin))
        image = args.image if args.image is not None else payload.get("image")
        result = run(image)
        emit({"ok": True, "skill": SKILL, "result": result})
        return 0
    except SkillError as exc:
        error = {"code": exc.code, "message": str(exc), **exc.details}
        emit({"ok": False, "skill": SKILL, "error": error})
        return 2
    except Exception as exc:
        emit(
            {
                "ok": False,
                "skill": SKILL,
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": str(exc),
                    "cv_status": "failed",
                    "model_status": "not_configured",
                },
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
