#!/usr/bin/env python3
"""Generate deterministic synthetic event photos for pipeline demos."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
except ImportError:
    Image = ImageDraw = ImageEnhance = ImageFilter = None


WIDTH = 800
HEIGHT = 600
QUALITY_PROFILES = (
    ("clear", "正常清晰"),
    ("underexposed", "严重欠曝"),
    ("color_cast", "明显偏色"),
    ("tilted", "画面倾斜"),
    ("blurred", "严重模糊"),
)
STAGES = (
    ("arrival", "宾客入场"),
    ("ceremony", "仪式"),
    ("group_photo", "合影"),
    ("celebration", "庆祝"),
    ("reception", "宴会"),
)


def _interpolate(start: tuple[int, int, int], end: tuple[int, int, int], amount: float):
    return tuple(round(a + (b - a) * amount) for a, b in zip(start, end))


def _draw_background(draw, rng: random.Random, stage_id: str) -> None:
    """Paint a detailed outdoor event scene using actual RGB pixels."""
    sky_top = (96, 161, 196)
    sky_bottom = (226, 194, 148)
    for y in range(HEIGHT):
        draw.line((0, y, WIDTH, y), fill=_interpolate(sky_top, sky_bottom, y / HEIGHT))

    # Distant hills and the venue give each image recognizable environmental detail.
    draw.polygon(
        [(0, 286), (108, 210), (214, 278), (335, 195), (492, 273),
         (641, 205), (WIDTH, 265), (WIDTH, 418), (0, 418)],
        fill=(83, 111, 89),
    )
    draw.polygon(
        [(0, 345), (147, 283), (291, 339), (445, 273), (613, 333),
         (WIDTH, 284), (WIDTH, 474), (0, 474)],
        fill=(95, 133, 89),
    )

    draw.rectangle((0, 385, WIDTH, HEIGHT), fill=(92, 131, 82))
    draw.polygon([(0, 512), (206, 416), (462, 504), (664, 407), (WIDTH, 490),
                  (WIDTH, HEIGHT), (0, HEIGHT)], fill=(120, 146, 91))

    # House, patio and awning.
    draw.polygon([(39, 287), (178, 186), (327, 287)], fill=(92, 67, 54))
    draw.rectangle((57, 281, 308, 421), fill=(226, 207, 171))
    draw.rectangle((86, 307, 153, 370), fill=(105, 157, 173))
    draw.rectangle((211, 307, 277, 370), fill=(105, 157, 173))
    draw.line((120, 307, 120, 370), fill=(229, 219, 188), width=3)
    draw.line((244, 307, 244, 370), fill=(229, 219, 188), width=3)
    draw.rectangle((163, 345, 202, 421), fill=(107, 77, 57))

    if stage_id == "reception":
        draw.rectangle((530, 270, 764, 397), fill=(231, 214, 182))
        draw.polygon([(514, 270), (647, 194), (780, 270)], fill=(111, 83, 65))
        draw.rectangle((562, 307, 730, 326), fill=(108, 145, 153))
        draw.line((625, 307, 625, 326), fill=(235, 220, 188), width=3)

    # Trees and irregular foliage.
    for trunk_x, trunk_y, crown_r in ((18, 351, 112), (366, 337, 75), (750, 350, 124)):
        draw.rectangle((trunk_x - 13, trunk_y - 114, trunk_x + 14, 423),
                       fill=(83, 65, 48))
        for _ in range(125):
            cx = trunk_x + rng.randint(-crown_r, crown_r)
            cy = trunk_y - 125 + rng.randint(-crown_r, crown_r)
            distance = ((cx - trunk_x) ** 2 + (cy - (trunk_y - 125)) ** 2) ** 0.5
            if distance <= crown_r:
                green = rng.randint(77, 132)
                radius = rng.randint(4, 12)
                draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                             fill=(rng.randint(42, 81), green, rng.randint(47, 70)))

    # A small flower arch marks the ceremony and portrait stages.
    if stage_id in ("ceremony", "group_photo"):
        arch_left, arch_top = (297, 214) if stage_id == "ceremony" else (321, 251)
        arch_width, arch_height = (205, 230) if stage_id == "ceremony" else (158, 183)
        draw.arc(
            (arch_left, arch_top, arch_left + arch_width, arch_top + arch_height),
            180, 360, fill=(217, 194, 156), width=9,
        )
        draw.line((arch_left, arch_top + arch_height // 2, arch_left, 452),
                  fill=(217, 194, 156), width=9)
        draw.line((arch_left + arch_width, arch_top + arch_height // 2,
                   arch_left + arch_width, 452), fill=(217, 194, 156), width=9)
        for _ in range(90):
            x = rng.choice((rng.randint(arch_left - 12, arch_left + 18),
                            rng.randint(arch_left + arch_width - 18,
                                        arch_left + arch_width + 12)))
            y = rng.randint(arch_top + 16, arch_top + arch_height // 2 + 30)
            color = rng.choice(((242, 220, 208), (246, 231, 204), (218, 180, 172)))
            draw.ellipse((x - 3, y - 4, x + 3, y + 4), fill=color)

    # Distant guests and tables.
    guest_count = rng.randint(13, 20)
    for _ in range(guest_count):
        x = rng.randint(33, WIDTH - 30)
        y = rng.randint(397, 479)
        scale = rng.uniform(0.65, 1.0)
        head_r = max(3, round(6 * scale))
        draw.ellipse((x - head_r, y - 30 * scale, x + head_r, y - 18 * scale),
                     fill=rng.choice(((199, 151, 115), (225, 184, 142), (150, 104, 79))))
        draw.ellipse((x - head_r - 1, y - 34 * scale, x + head_r + 1, y - 23 * scale),
                     fill=rng.choice(((69, 51, 43), (112, 76, 52), (64, 65, 63))))
        draw.polygon(
            [(x - 9 * scale, y - 18 * scale), (x + 9 * scale, y - 18 * scale),
             (x + 15 * scale, y + 8 * scale), (x - 15 * scale, y + 8 * scale)],
            fill=rng.choice(((169, 113, 106), (91, 117, 134), (192, 171, 129),
                             (102, 122, 91), (197, 196, 183))),
        )

    # Light strands, tables and foreground flowers.
    for x, y in ((0, 176), (800, 183)):
        draw.line((x, y, 399, 244), fill=(54, 71, 74), width=2)
    for t in (0.17, 0.32, 0.48, 0.64, 0.8):
        x = round(800 * t)
        y = round(176 + (244 - 176) * t)
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(255, 235, 170))

    table_y = 519 if stage_id in ("arrival", "ceremony") else 538
    draw.polygon([(40, table_y), (105, table_y - 19), (171, table_y),
                  (165, table_y + 10), (48, table_y + 10)], fill=(234, 220, 193))
    draw.rectangle((58, table_y + 9, 65, table_y + 54), fill=(92, 71, 55))
    draw.rectangle((151, table_y + 9, 158, table_y + 54), fill=(92, 71, 55))
    for _ in range(38):
        x = rng.randint(90, 145)
        y = rng.randint(table_y - 40, table_y - 19)
        radius = rng.randint(2, 5)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                     fill=rng.choice(((239, 216, 206), (244, 233, 201),
                                      (198, 137, 132), (240, 241, 220))))


def _draw_person(draw, x: int, ground: int, scale: float, rng: random.Random,
                 *, outfit: tuple[int, int, int] | None = None, bride: bool = False) -> None:
    skin = rng.choice(((218, 173, 140), (190, 137, 109), (232, 194, 159)))
    head_r = 14 * scale
    head_top = ground - 148 * scale
    draw.ellipse((x - head_r, head_top, x + head_r, head_top + 35 * scale), fill=skin)
    hair = rng.choice(((55, 44, 40), (93, 64, 48), (145, 111, 78)))
    draw.pieslice((x - 15 * scale, head_top - 4 * scale,
                   x + 15 * scale, head_top + 24 * scale), 180, 360, fill=hair)
    draw.ellipse((x - 15 * scale, head_top + 7 * scale,
                  x + 15 * scale, head_top + 18 * scale), fill=hair)
    draw.line((x - 7 * scale, head_top + 17 * scale,
               x - 3 * scale, head_top + 17 * scale), fill=(68, 53, 47), width=2)
    draw.line((x + 3 * scale, head_top + 17 * scale,
               x + 7 * scale, head_top + 17 * scale), fill=(68, 53, 47), width=2)
    draw.line((x - 4 * scale, head_top + 26 * scale,
               x + 5 * scale, head_top + 26 * scale), fill=(139, 86, 77), width=2)
    draw.rectangle((x - 5 * scale, ground - 115 * scale,
                    x + 5 * scale, ground - 101 * scale), fill=skin)

    clothing = outfit or rng.choice(((117, 98, 135), (76, 108, 119),
                                     (169, 111, 102), (91, 112, 83),
                                     (202, 180, 148)))
    shoulder = 22 * scale
    if bride:
        draw.polygon(
            [(x - 7 * scale, ground - 105 * scale),
             (x + 7 * scale, ground - 105 * scale),
             (x + 36 * scale, ground), (x - 36 * scale, ground)],
            fill=(245, 233, 213),
        )
        draw.line((x - 3 * scale, ground - 103 * scale,
                   x + 25 * scale, ground - 4 * scale), fill=(225, 210, 188), width=2)
    else:
        draw.polygon(
            [(x - shoulder, ground - 105 * scale),
             (x - 12 * scale, ground - 112 * scale),
             (x + 12 * scale, ground - 112 * scale),
             (x + shoulder, ground - 105 * scale),
             (x + 24 * scale, ground - 38 * scale),
             (x + 17 * scale, ground - 35 * scale),
             (x + 14 * scale, ground),
             (x - 13 * scale, ground),
             (x - 16 * scale, ground - 35 * scale),
             (x - 23 * scale, ground - 38 * scale)],
            fill=clothing,
        )
        draw.line((x, ground - 108 * scale, x + 5 * scale, ground - 43 * scale),
                  fill=tuple(max(0, c - 22) for c in clothing), width=2)
    arm_color = skin
    draw.line((x - shoulder * 0.75, ground - 95 * scale,
               x - shoulder * 1.1, ground - 51 * scale), fill=arm_color,
              width=max(2, round(8 * scale)))
    draw.line((x + shoulder * 0.75, ground - 95 * scale,
               x + shoulder * 1.1, ground - 51 * scale), fill=arm_color,
              width=max(2, round(8 * scale)))
    draw.line((x - 9 * scale, ground - 2 * scale,
               x - 11 * scale, ground + 20 * scale), fill=(54, 51, 48),
              width=max(2, round(8 * scale)))
    draw.line((x + 9 * scale, ground - 2 * scale,
               x + 11 * scale, ground + 20 * scale), fill=(54, 51, 48),
              width=max(2, round(8 * scale)))


def _make_scene(rng: random.Random, stage_id: str):
    image = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    _draw_background(draw, rng, stage_id)

    people = [
        (205, 578, 1.03, False),
        (308, 583, 1.13, False),
        (409, 577, 1.08, stage_id == "ceremony"),
        (493, 583, 1.12, stage_id in ("ceremony", "group_photo")),
        (598, 578, 0.98, False),
    ]
    if stage_id == "arrival":
        people = people[1:]
    elif stage_id == "celebration":
        people = [
            (205, 578, 1.03, False), (308, 583, 1.13, False),
            (409, 577, 1.08, False), (493, 583, 1.12, False),
            (598, 578, 0.98, False),
        ]

    draw = ImageDraw.Draw(image)
    for index, (x, y, scale, bride) in enumerate(people):
        _draw_person(draw, x + rng.randint(-12, 12), y, scale, rng, bride=bride)
        if index == 0 and stage_id == "celebration":
            # Raised hands make this scene read as a candid celebration.
            draw.line((x - 21, y - 103, x - 39, y - 152), fill=(213, 168, 135), width=9)
            draw.line((x + 20, y - 103, x + 40, y - 147), fill=(213, 168, 135), width=9)

    # Mild sensor-like texture helps the rendered scene read as a photograph.
    noise = Image.new("L", (WIDTH // 2, HEIGHT // 2))
    noise.putdata([
        rng.getrandbits(8) for _ in range(noise.width * noise.height)
    ])
    noise = noise.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC).convert("RGB")
    return Image.blend(image, noise, 0.035)


def _apply_profile(image, profile_id: str, rng: random.Random):
    if profile_id == "underexposed":
        image = ImageEnhance.Brightness(image).enhance(rng.uniform(0.12, 0.18))
    elif profile_id == "color_cast":
        red, green, blue = image.split()
        red = red.point(lambda value: round(value * 0.46))
        green = green.point(lambda value: min(255, round(value * 1.12)))
        blue = blue.point(lambda value: min(255, round(value * 1.38)))
        image = Image.merge("RGB", (red, green, blue))
    elif profile_id == "tilted":
        angle = rng.choice((-1, 1)) * rng.uniform(12, 17)
        fill = image.getpixel((3, 3))
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC,
                             expand=False, fillcolor=fill)
    elif profile_id == "blurred":
        image = image.filter(ImageFilter.GaussianBlur(radius=rng.uniform(9, 13)))
    return image


def _save_image(image, path: Path, image_format: str) -> None:
    if image_format == "JPEG":
        image.save(path, format="JPEG", quality=93, subsampling=0, optimize=True)
    else:
        image.save(path, format="PNG", optimize=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Generate deterministic, Pillow-decodable synthetic event photos with "
            "real pixel-level quality defects."
        ),
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("test_photos"),
        help="output directory (default: ./test_photos)",
    )
    parser.add_argument(
        "--count", type=int, default=20,
        help="number of photos; a count of at least 5 includes every quality profile",
    )
    parser.add_argument(
        "--seed", type=int, default=20261218,
        help="random seed for reproducible scenes and defects (default: 20261218)",
    )
    parser.add_argument(
        "--format", choices=("mixed", "jpg", "png"), default="mixed",
        help="output encoding; mixed alternates real JPEG and PNG files (default: mixed)",
    )
    parser.add_argument(
        "--omit-stage", choices=tuple(stage[0] for stage in STAGES), default=None,
        help="leave this required demo stage unassigned to illustrate a coverage gap",
    )
    return parser


def _format_for(index: int, requested_format: str) -> str:
    if requested_format == "mixed":
        return "JPEG" if index % 2 == 0 else "PNG"
    return "JPEG" if requested_format == "jpg" else "PNG"


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error("--count must be at least 1")
    if Image is None:
        parser.error("Pillow is required; install the project dependency 'Pillow'")

    output_dir = args.output_dir.expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)
    if not output_dir.is_dir():
        parser.error(f"output path is not a directory: {output_dir}")

    rng = random.Random(args.seed)
    available_stages = [stage for stage in STAGES if stage[0] != args.omit_stage]
    samples = []

    for index in range(args.count):
        profile_id, profile_label = QUALITY_PROFILES[index % len(QUALITY_PROFILES)]
        stage_id, _ = available_stages[index % len(available_stages)]
        image_format = _format_for(index, args.format)
        extension = "jpg" if image_format == "JPEG" else "png"
        filename = f"photo_{index + 1:04d}_{profile_id}.{extension}"

        image = _make_scene(rng, stage_id)
        image = _apply_profile(image, profile_id, rng)
        _save_image(image, output_dir / filename, image_format)
        samples.append({
            "filename": filename,
            "format": image_format,
            "stage_id": stage_id,
            "quality_profile": profile_id,
            "quality_profile_label": profile_label,
            "transform": {
                "clear": "scene rendered without an intentional defect",
                "underexposed": "pixel brightness reduced to approximately 12-18 percent",
                "color_cast": "red, green, and blue channels remapped",
                "tilted": "image rotated approximately 12-17 degrees",
                "blurred": "Gaussian blur applied with radius approximately 9-13 pixels",
            }[profile_id],
        })

    mapped_stages = []
    for stage_id, stage_label in STAGES:
        filenames = [
            sample["filename"] for sample in samples
            if sample["stage_id"] == stage_id
        ]
        mapped_stages.append({
            "stage_id": stage_id,
            "label": stage_label,
            "required_for_demo": True,
            "assigned_files": filenames,
            "coverage_gap_in_generator_mapping": not filenames,
        })

    manifest = {
        "seed": args.seed,
        "requested_count": args.count,
        "requested_format": args.format,
        "intentionally_omitted_stage": args.omit_stage,
        "metadata_notice": (
            "Quality profiles and stage assignments are deterministic generator "
            "metadata, not image-recognition results, quality scores, or model output."
        ),
        "stages": mapped_stages,
        "photos": samples,
    }
    manifest_path = output_dir / "stage_mapping.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Generated {len(samples)} photos in {output_dir.resolve()}")
    print(f"Stage mapping: {manifest_path.resolve()}")
    if args.omit_stage:
        print(f"Intentional demo gap: {args.omit_stage}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
