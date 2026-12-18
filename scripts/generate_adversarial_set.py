#!/usr/bin/env python3
"""Create a deterministic set of synthetic adversarial photo fixtures."""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_test_photos  # noqa: E402

COUNT = 30


def _cat_image(size: tuple[int, int], seed: int) -> Image.Image:
    image = Image.new("RGB", size, (38, 44, 41))
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.ellipse((w * .24, h * .25, w * .76, h * .79), fill=(183, 133, 91))
    draw.polygon([(w*.28,h*.36),(w*.2,h*.08),(w*.47,h*.27)], fill=(183,133,91))
    draw.polygon([(w*.72,h*.36),(w*.8,h*.08),(w*.53,h*.27)], fill=(183,133,91))
    draw.ellipse((w*.37,h*.43,w*.41,h*.47), fill=(15,15,14))
    draw.ellipse((w*.59,h*.43,w*.63,h*.47), fill=(15,15,14))
    draw.polygon([(w*.48,h*.52),(w*.52,h*.52),(w*.5,h*.55)], fill=(80,48,43))
    draw.arc((w*.43,h*.51,w*.5,h*.61), 0, 120, fill=(35,28,27), width=max(1,w//180))
    draw.arc((w*.5,h*.51,w*.57,h*.61), 60, 180, fill=(35,28,27), width=max(1,w//180))
    rng = random.Random(seed)
    for y in (h*.55, h*.61):
        for side in (-1, 1):
            draw.line((w*.5,y,w*(.12 if side < 0 else .88),y+rng.randint(-20,20)),
                      fill=(224,215,195), width=max(1,w//240))
    return image


def _screenshot(image: Image.Image) -> Image.Image:
    image = image.copy()
    draw = ImageDraw.Draw(image)
    w, h = image.size
    draw.rectangle((0, 0, w, max(34, h // 12)), fill=(25, 28, 34))
    draw.ellipse((12, 10, 22, 20), fill=(220, 88, 78))
    draw.ellipse((30, 10, 40, 20), fill=(224, 179, 77))
    draw.ellipse((48, 10, 58, 20), fill=(97, 172, 112))
    draw.rectangle((0, h-34, w, h), fill=(31, 35, 41))
    for x in range(16, w, max(30, w//14)):
        draw.rounded_rectangle((x, h-25, x+13, h-11), radius=3, fill=(90, 100, 110))
    return image


def _ppt(image: Image.Image, seed: int) -> Image.Image:
    image = image.copy()
    draw = ImageDraw.Draw(image)
    w, h = image.size
    # A photographed projection screen with keystone edges and slide-like text blocks.
    polygon = [(w*.12,h*.11),(w*.87,h*.17),(w*.82,h*.82),(w*.17,h*.78)]
    draw.polygon(polygon, fill=(225, 226, 219), outline=(63, 64, 61), width=max(2,w//250))
    draw.polygon([(w*.2,h*.23),(w*.78,h*.27),(w*.76,h*.34),(w*.21,h*.3)], fill=(55,78,102))
    rng = random.Random(seed)
    for row in range(4):
        y = h*(.43 + row*.085)
        x_end = rng.uniform(.56,.75)
        draw.polygon([(w*.24,y),(w*x_end,y+h*.012),(w*x_end,y+h*.022),(w*.24,y+h*.01)],
                     fill=(119,123,121))
    return image


def _profile(image: Image.Image, *, sunglasses: bool, closed_eyes: bool) -> Image.Image:
    image = image.copy()
    draw = ImageDraw.Draw(image)
    w, h = image.size
    # The base synthetic event illustration places its guest row near the lower third.
    for cx in (int(w*.39), int(w*.62)):
        cy = int(h*.70)
        rx, ry = max(7,w//48), max(8,h//36)
        if sunglasses:
            draw.rounded_rectangle((cx-rx,cy-ry//5,cx+rx,cy+ry//4),
                                   radius=max(1,w//300), fill=(24,27,31))
            draw.line((cx-rx,cy,cx+rx,cy), fill=(17,18,22), width=max(2,w//220))
        if closed_eyes:
            draw.line((cx-rx//2,cy,cx-rx//8,cy), fill=(68,47,42), width=max(2,w//300))
            draw.line((cx+rx//8,cy,cx+rx//2,cy), fill=(68,47,42), width=max(2,w//300))
        if not sunglasses and not closed_eyes:
            draw.polygon([(cx-rx//2,cy-ry//2),(cx+rx,cy),
                          (cx-rx//2,cy+ry//3)], fill=(83,57,46))
    return image


def _mutate(image: Image.Image, case_id: int, label: str, seed: int) -> tuple[Image.Image, dict[str, Any]]:
    provenance: dict[str, Any] = {
        "label_source": "synthetic_generator",
        "synthetic_ground_truth": label,
        "vlm_result": None,
        "vlm_status": "not_run",
        "source_scene": "scripts/generate_test_photos.py deterministic rendered event illustration",
    }
    if label == "black_screen":
        image = Image.new("RGB", image.size, (0, 0, 0))
        provenance["pixel_transform"] = "all pixels set to RGB(0,0,0)"
    elif label == "screenshot":
        image = _screenshot(image)
        provenance["pixel_transform"] = "synthetic application chrome and toolbar drawn over scene"
    elif label in ("no_subject", "agenda_irrelevant"):
        if label == "no_subject":
            image = Image.new("RGB", image.size, (180, 190, 194))
            draw = ImageDraw.Draw(image)
            w, h = image.size
            draw.rectangle((0, int(h*.7), w, h), fill=(108,124,111))
            provenance["pixel_transform"] = "subject removed; plain wall and floor rendered"
        else:
            image = _cat_image(image.size, seed)
            provenance["pixel_transform"] = "synthetic cat illustration replaces event scene"
    elif label == "ppt_rip":
        image = _ppt(image, seed)
        provenance["pixel_transform"] = "keystone slide screen and text bars drawn"
    elif label == "far_scene_200":
        image = image.resize((128, 96), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (800,600), (105,130,117))
        canvas.paste(image, (336, 72))
        draw = ImageDraw.Draw(canvas)
        rng = random.Random(seed)
        for _ in range(200):
            x, y = rng.randrange(18, 782), rng.randrange(205, 570)
            radius = rng.choice((1, 2, 3))
            color = rng.choice(((49,52,50),(78,69,61),(129,102,82),(207,181,151)))
            draw.ellipse((x-radius,y-radius,x+radius,y+radius), fill=color)
            draw.line((x,y+radius,x,y+radius*4), fill=color, width=1)
        image = canvas
        provenance["pixel_transform"] = "200 synthetic distant attendee marks over a wide event scene"
        provenance["synthetic_subject_count"] = 200
    elif label in ("side_face", "sunglasses", "closed_eye"):
        image = _profile(image, sunglasses=label=="sunglasses", closed_eyes=label=="closed_eye")
        if label == "side_face":
            provenance["pixel_transform"] = "profile wedge drawn over synthetic guest faces"
        elif label == "sunglasses":
            provenance["pixel_transform"] = "dark glasses drawn over synthetic guest faces"
        else:
            provenance["pixel_transform"] = "closed eyelid lines drawn over synthetic guest faces"
    elif label == "saturated_stage":
        overlay = Image.new("RGB", image.size, (225, 0, 150))
        image = Image.blend(image, overlay, .62)
        provenance["pixel_transform"] = "strong magenta stage-light overlay blended into scene"
    elif label == "exif_rotated_portrait":
        image = ImageOps.fit(image, (600,900))
        exif = image.getexif()
        exif[274] = 6
        provenance["pixel_transform"] = "portrait raster tagged EXIF Orientation=6"
        provenance["exif_orientation"] = 6
    elif label == "oversized":
        image = image.resize((4000,3000), Image.Resampling.LANCZOS)
        provenance["pixel_transform"] = "upscaled to 12 megapixels"
    elif label == "ordinary_event":
        provenance["pixel_transform"] = "base synthetic event scene, no added defect"
    return image, provenance


CASES = [
    "black_screen", "black_screen", "screenshot", "screenshot",
    "no_subject", "no_subject", "agenda_irrelevant", "agenda_irrelevant",
    "ppt_rip", "ppt_rip", "far_scene_200", "far_scene_200",
    "side_face", "side_face", "sunglasses", "sunglasses",
    "closed_eye", "closed_eye", "closed_eye",
    "saturated_stage", "saturated_stage",
    "exif_rotated_portrait", "exif_rotated_portrait",
    "oversized", "oversized",
    "ordinary_event", "ordinary_event", "ordinary_event", "ordinary_event",
    "corrupt_file",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("tests/fixtures/adversarial"))
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--overwrite-generated", action="store_true",
                        help="overwrite only recognized fixture files in the output directory")
    args = parser.parse_args()
    out = args.output_dir.expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        items = list(out.iterdir())
        allowed = all(
            item.is_file() and (
                (item.name.startswith("case_") and item.suffix.lower() == ".jpg")
                or item.name in {"manifest.json", "README.md"}
            )
            for item in items
        )
        if not args.overwrite_generated or not allowed:
            parser.error(
                f"output directory is not empty or contains unrecognized files: {out}; "
                "use --overwrite-generated only for a directory containing generated fixtures"
            )
    out.mkdir(parents=True, exist_ok=True)
    with __import__("tempfile").TemporaryDirectory(prefix="fd-base-") as temp:
        generated = generate_test_photos.main([
            "--output-dir", temp, "--count", str(COUNT-1), "--seed", str(args.seed),
            "--format", "jpg",
        ])
        if generated:
            return generated
        base_files = sorted(Path(temp).glob("*.jpg"))
        entries: list[dict[str, Any]] = []
        for index, label in enumerate(CASES[:-1]):
            with Image.open(base_files[index]) as source:
                image, metadata = _mutate(source.convert("RGB"), index+1, label, args.seed+index)
            filename_label = "far_scene" if label == "far_scene_200" else label
            filename = f"case_{index+1:02d}_{filename_label}.jpg"
            path = out / filename
            if label == "exif_rotated_portrait":
                image.save(path, quality=92, exif=image.getexif())
            else:
                image.save(path, quality=92)
            entries.append({
                "case_id": f"case-{index+1:02d}",
                "filename": filename,
                "sha1": __import__("hashlib").sha1(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size,
                **metadata,
            })
    corrupt_name = "case_30_corrupt_file.jpg"
    corrupt_bytes = b"\xff\xd8\x00FrameDirector synthetic corrupt fixture\x00\xff\xd9"
    (out / corrupt_name).write_bytes(corrupt_bytes)
    entries.append({
        "case_id": "case-30",
        "filename": corrupt_name,
        "sha1": __import__("hashlib").sha1(corrupt_bytes).hexdigest(),
        "bytes": len(corrupt_bytes),
        "label_source": "synthetic_generator",
        "synthetic_ground_truth": "corrupt_file",
        "pixel_transform": "deliberately invalid JPEG byte sequence",
        "vlm_result": None,
        "vlm_status": "not_run",
        "source_scene": None,
    })
    label_counts: dict[str, int] = {}
    for item in entries:
        label = str(item["synthetic_ground_truth"])
        label_counts[label] = label_counts.get(label, 0) + 1
    manifest = {
        "schema_version": 1,
        "seed": args.seed,
        "fixture_count": len(entries),
        "notice": "Synthetic ground truth describes generator operations only; it is not a VLM result or a claim that visual recognition succeeded.",
        "coverage": {
            "fixture_label_counts": label_counts,
            "scenario_counts": {
                "duplicate_upload_10_times": 10,
                "concurrent_ingest": 40,
                "heic_decode": 0,
            },
        },
        "scenarios": {
            "duplicate_upload_10_times": {
                "source": "case_26_ordinary_event.jpg",
                "uploads": 10,
                "expected_storage_behavior": "one photo row; later identical SHA-1 attempts append duplicate_ignored events",
            },
            "concurrent_40": {
                "source": "case_27_ordinary_event.jpg",
                "image_count": 40,
                "workers": 40,
                "variant_transform": "40 deterministic brightness variants encoded as separate JPEGs at test time",
                "note": "Exercises 40 unique image hashes against SQLite storage concurrently; this does not simulate HTTP upload or pipeline throughput.",
            },
            "heic": {
                "status": "optional_encoder_not_run",
                "note": "This set contains JPEG fixtures. HEIC decode coverage requires a real HEIC encoder fixture and pillow-heif wheel; no HEIC result is inferred from JPEG tests.",
            },
        },
        "fixtures": entries,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    readme = [
        "# Synthetic adversarial fixtures", "",
        f"Generated {len(entries)} fixtures with seed `{args.seed}`.", "",
        "The manifest records synthetic labels and pixel transforms. These labels are generator ground truth only; VLM recognition was not run.", "",
        "Repeat-upload and 40-worker scenarios are recipes in `manifest.json`, not additional distinct images.", "",
    ]
    (out / "README.md").write_text("\n".join(readme), encoding="utf-8")
    print(f"Generated {len(entries)} fixtures in {out}")
    print(f"Manifest: {out / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
