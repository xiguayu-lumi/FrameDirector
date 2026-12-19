"""Fetch public HackFlows S1 previews and build a local director review pack."""

from __future__ import annotations

import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.pipeline.core import BLINK_THRESHOLD, fast_analyze  # noqa: E402


SITE = "https://hackflows.cn"
BASE = f"{SITE}/photo-live"
ALBUM = "s1"
ALBUM_API = f"{BASE}/api/albums/{ALBUM}"
OUT = ROOT / "data" / "hackflows_live"
RAW = OUT / "raw"
DIRECTOR = OUT / "for_director"
MAX_PHOTOS = 80
PAGE_SIZE = 48
MIN_WIDTH = 600
BURST_MAX_DISTANCE = 6
BURST_MAX_SECONDS = 7 * 60
STAGE_SATURATION_THRESHOLD = 0.18


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _shot_time(photo: dict[str, Any]) -> datetime:
    value = photo.get("shot_at") or photo.get("created_at")
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.min.replace(tzinfo=timezone.utc)


def _get_photos(client: httpx.Client) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    headers = {"Accept": "application/json", "Referer": f"{BASE}/"}
    album_response = client.get(f"{ALBUM_API}?track=0", headers=headers)
    album_response.raise_for_status()
    album_payload = album_response.json()
    album = album_payload.get("album") or {}

    photos: list[dict[str, Any]] = []
    total = MAX_PHOTOS
    for offset in range(0, MAX_PHOTOS, PAGE_SIZE):
        response = client.get(
            f"{ALBUM_API}/photos",
            params={
                "tab": "live",
                "sort": "desc",
                "limit": str(PAGE_SIZE),
                "offset": str(offset),
            },
            headers=headers,
        )
        response.raise_for_status()
        page = response.json()
        total = min(int(page.get("total") or MAX_PHOTOS), MAX_PHOTOS)
        photos.extend(page.get("photos") or [])
        if not page.get("has_more") or len(photos) >= total:
            break
    return album, photos[:MAX_PHOTOS]


def _fetch_preview(
    client: httpx.Client, photo: dict[str, Any]
) -> tuple[dict[str, Any], bytes | None, str | None]:
    if photo.get("media_type") != "photo":
        return photo, None, "not_a_photo"
    if int(photo.get("width") or 0) < MIN_WIDTH:
        return photo, None, "metadata_width_below_600"
    name = str(photo.get("original_name") or "").lower()
    if re.search(r"(?:^|[_ .-])(logo|icon|qr|qrcode|watermark)(?:[_ .-]|$)", name):
        return photo, None, "asset_name_filter"

    candidates = [photo.get("preview_url"), photo.get("thumb_url")]
    headers = {"Referer": f"{BASE}/"}
    last_error = "preview_url_missing"
    for relative_url in candidates:
        if not relative_url:
            continue
        for attempt in range(2):
            try:
                response = client.get(urljoin(f"{SITE}/", relative_url), headers=headers)
                response.raise_for_status()
                with Image.open(BytesIO(response.content)) as opened:
                    image = ImageOps.exif_transpose(opened).convert("RGB")
                    if image.width < MIN_WIDTH:
                        return photo, None, "decoded_width_below_600"
                    if image.width < 1 or image.height < 1:
                        return photo, None, "invalid_dimensions"
                return photo, response.content, None
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt == 0:
                    continue
    return photo, None, last_error


def _prepare_photo(photo: dict[str, Any], content: bytes) -> tuple[Image.Image, float]:
    with Image.open(BytesIO(content)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    array = np.asarray(image, dtype=np.uint8)
    channels = array.astype(np.int16)
    high = channels.max(axis=2)
    low = channels.min(axis=2)
    saturation = (high - low) / np.maximum(high, 1)
    vivid = (saturation >= 0.65) & (high >= 90)
    saturation_fraction = float(vivid.mean())

    # Exclude only QR dominated frames; a QR code in the background is retained.
    try:
        import cv2

        reduced = image.copy()
        reduced.thumbnail((640, 640), Image.Resampling.LANCZOS)
        gray = cv2.cvtColor(np.asarray(reduced), cv2.COLOR_RGB2GRAY)
        points = cv2.QRCodeDetector().detect(gray)[1]
        if points is not None:
            xs = points[0, :, 0]
            ys = points[0, :, 1]
            area_fraction = (
                max(0.0, float(xs.max() - xs.min()))
                * max(0.0, float(ys.max() - ys.min()))
                / (gray.shape[0] * gray.shape[1])
            )
            if area_fraction >= 0.4:
                raise ValueError("qr_dominant_frame")
    except ValueError:
        raise
    except Exception:
        pass
    return image, saturation_fraction


def _hamming(left: str, right: str) -> int:
    return (int(left, 16) ^ int(right, 16)).bit_count()


def _find_bursts(rows: list[dict[str, Any]]) -> list[list[int]]:
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i, current in enumerate(rows):
        current_hash = current.get("duplicate_hint")
        if not current_hash:
            continue
        for j in range(i + 1, len(rows)):
            other = rows[j]
            if not other.get("duplicate_hint"):
                continue
            seconds = abs((_shot_time(current) - _shot_time(other)).total_seconds())
            if seconds > BURST_MAX_SECONDS:
                continue
            if _hamming(current_hash, other["duplicate_hint"]) <= BURST_MAX_DISTANCE:
                left, right = find(i), find(j)
                if left != right:
                    parent[right] = left

    groups: dict[int, list[int]] = {}
    for index in range(len(rows)):
        groups.setdefault(find(index), []).append(index)
    return [group for group in groups.values() if len(group) >= 3]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    windows = Path("C:/Windows/Fonts")
    candidates = (
        [windows / "msyhbd.ttc", windows / "simhei.ttf", windows / "msyh.ttc"]
        if bold
        else [windows / "msyh.ttc", windows / "simhei.ttf", windows / "segoeui.ttf"]
    )
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                pass
    return ImageFont.load_default()


def _wrapped_lines(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int
) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and draw.textlength(candidate, font=font) > width:
            lines.append(current)
            current = char
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def _closed_boxes(row: dict[str, Any]) -> list[dict[str, float]]:
    detection = row.get("face_detection") or {}
    return detection.get("closed_eye_boxes") or []


def _draw_photo(
    canvas: Image.Image,
    row: dict[str, Any],
    bounds: tuple[int, int, int, int],
    *,
    label_font: ImageFont.ImageFont,
    max_image_height: int,
    show_boxes: bool,
) -> None:
    draw = ImageDraw.Draw(canvas)
    x0, y0, width, height = bounds
    image = Image.open(row["path"]).convert("RGB")
    image.thumbnail((width - 20, max_image_height), Image.Resampling.LANCZOS)
    x = x0 + (width - image.width) // 2
    y = y0 + (max_image_height - image.height) // 2
    canvas.paste(image, (x, y))

    if show_boxes and row.get("width") and row.get("height"):
        sx = image.width / row["width"]
        sy = image.height / row["height"]
        for box in _closed_boxes(row):
            x1 = x + round(box["x"] * row["width"] * sx)
            y1 = y + round(box["y"] * row["height"] * sy)
            x2 = x + round((box["x"] + box["width"]) * row["width"] * sx)
            y2 = y + round((box["y"] + box["height"]) * row["height"] * sy)
            draw.rectangle((x1, y1, x2, y2), outline=(224, 30, 40), width=4)

    metrics = row.get("metrics") or {}
    sat_tag = "舞台光" if row.get("stage_light") else "普通光"
    blink = row.get("max_blink_score")
    blink_text = f"{blink:.2f}" if blink is not None else "N/A"
    label = (
        f'{row["filename"]} | {row.get("faces_count", 0)}人 | '
        f'blink:{blink_text} | L:{metrics.get("mean_luminance", 0):.0f} | {sat_tag}'
    )
    lines = _wrapped_lines(draw, label, label_font, width - 24)
    text_y = y0 + max_image_height + 8
    for line in lines[:3]:
        draw.text((x0 + 12, text_y), line, fill=(22, 24, 28), font=label_font)
        text_y += label_font.size + 4


def _contact_sheets(rows: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    page_size = 16
    cell_width = 500
    image_height = 260
    cell_height = 350
    title_font = _font(25, bold=True)
    label_font = _font(18)
    for page_start in range(0, len(rows), page_size):
        page = rows[page_start : page_start + page_size]
        page_number = page_start // page_size + 1
        canvas = Image.new("RGB", (2000, 64 + 4 * cell_height), "white")
        draw = ImageDraw.Draw(canvas)
        draw.text(
            (22, 17),
            f"HackFlows S1 | {page_start + 1:03d}-{page_start + len(page):03d} | {len(rows)} photos",
            fill=(22, 24, 28),
            font=title_font,
        )
        for index, row in enumerate(page):
            x = (index % 4) * cell_width
            y = 64 + (index // 4) * cell_height
            _draw_photo(
                canvas,
                row,
                (x, y, cell_width, cell_height),
                label_font=label_font,
                max_image_height=image_height,
                show_boxes=True,
            )
        filename = f"contact_sheet_{page_number:02d}.jpg"
        canvas.save(DIRECTOR / filename, format="JPEG", quality=85, optimize=True)
        names.append(filename)
    return names


def _recommend(row: dict[str, Any], burst_ids: set[str], sharp_median: float) -> str:
    metrics = row.get("metrics") or {}
    if _closed_boxes(row):
        return "闭眼 / 高眨眼复核"
    if row["filename"] in burst_ids:
        return "疑似连拍组"
    if row.get("stage_light") and metrics.get("mean_luminance", 0) < 100:
        return "暗场 / 高饱和舞台光待救"
    if row.get("faces_count", 0) >= 2:
        return "清晰睁眼多人合影" if metrics.get("laplacian_variance", 0) >= sharp_median else "多人合影复核"
    if metrics.get("mean_luminance", 0) < 55:
        return "欠曝待救"
    if metrics.get("laplacian_variance", 0) >= sharp_median:
        return "高清封面 / 瀑布流候选"
    return "普通场景样本"


def _candidate_groups(rows: list[dict[str, Any]], bursts: list[list[int]]) -> list[tuple[str, list[dict[str, Any]]]]:
    sharpness = [r.get("metrics", {}).get("laplacian_variance", 0) for r in rows]
    sharp_median = float(np.median(sharpness)) if sharpness else 0.0

    def unique(items: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
        seen: set[str] = set()
        result = []
        for row in items:
            if row["filename"] not in seen:
                seen.add(row["filename"])
                result.append(row)
            if len(result) == limit:
                break
        return result

    blink = unique(
        sorted(
            [
                r
                for r in rows
                if (r.get("max_blink_score") or 0) >= BLINK_THRESHOLD
            ],
            key=lambda r: r.get("max_blink_score") or 0,
            reverse=True,
        )
    )
    open_group = unique(
        sorted(
            [
                r
                for r in rows
                if r.get("faces_count", 0) >= 2 and not _closed_boxes(r)
            ],
            key=lambda r: r.get("metrics", {}).get("laplacian_variance", 0),
            reverse=True,
        )
    )
    stage = unique(
        sorted(
            [
                r
                for r in rows
                if r.get("stage_light")
                or r.get("metrics", {}).get("mean_luminance", 255) < 55
            ],
            key=lambda r: (
                r.get("stage_saturation_fraction", 0),
                -r.get("metrics", {}).get("mean_luminance", 255),
            ),
            reverse=True,
        )
    )
    burst = unique(
        [
            rows[index]
            for group in sorted(bursts, key=len, reverse=True)
            for index in sorted(group, key=lambda i: _shot_time(rows[i]))
        ]
    )

    horizontal = sorted(
        [r for r in rows if r.get("orientation") == "横"],
        key=lambda r: r.get("metrics", {}).get("laplacian_variance", 0),
        reverse=True,
    )
    vertical = sorted(
        [r for r in rows if r.get("orientation") == "竖"],
        key=lambda r: r.get("metrics", {}).get("laplacian_variance", 0),
        reverse=True,
    )
    clean = unique(horizontal[:2] + vertical[:2])
    if len(clean) < 3:
        clean = unique(
            clean
            + sorted(
                rows,
                key=lambda r: r.get("metrics", {}).get("laplacian_variance", 0),
                reverse=True,
            )
        )
    return [
        ("闭眼 / 高眨眼真人合影", blink),
        ("清晰睁眼多人合影", open_group),
        ("暗场 / 高饱和舞台光", stage),
        ("疑似连拍组（dHash 相近且时间接近）", burst),
        ("高清干净构图（横 / 竖图）", clean[:3]),
    ]


def _top_candidates(groups: list[tuple[str, list[dict[str, Any]]]]) -> str:
    width = 1800
    title_h = 58
    section_h = 366
    canvas = Image.new("RGB", (width, title_h + section_h * len(groups)), "white")
    draw = ImageDraw.Draw(canvas)
    title_font = _font(27, bold=True)
    heading_font = _font(22, bold=True)
    label_font = _font(18)
    draw.text((22, 16), "HackFlows S1 | TOP CANDIDATES", fill=(22, 24, 28), font=title_font)
    for group_index, (title, photos) in enumerate(groups):
        y = title_h + group_index * section_h
        draw.rectangle((0, y, width, y + section_h - 1), outline=(220, 223, 226), width=1)
        draw.text((22, y + 10), f"{title}  ({len(photos)})", fill=(22, 24, 28), font=heading_font)
        if not photos:
            draw.text((22, y + 78), "本批未检测到符合条件的样本", fill=(100, 102, 108), font=label_font)
            continue
        for index, row in enumerate(photos[:3]):
            x = index * 600
            _draw_photo(
                canvas,
                row,
                (x, y + 42, 600, section_h - 48),
                label_font=label_font,
                max_image_height=255,
                show_boxes=True,
            )
    filename = "TOP_CANDIDATES.jpg"
    canvas.save(DIRECTOR / filename, format="JPEG", quality=85, optimize=True)
    return filename


def _write_manifest(
    album: dict[str, Any],
    rows: list[dict[str, Any]],
    bursts: list[list[int]],
    candidate_groups: list[tuple[str, list[dict[str, Any]]]],
) -> None:
    burst_ids = {rows[index]["filename"] for group in bursts for index in group}
    sharpness = [r.get("metrics", {}).get("laplacian_variance", 0) for r in rows]
    sharp_median = float(np.median(sharpness)) if sharpness else 0.0
    lines = [
        "# HackFlows S1 活动实拍样张审片清单",
        "",
        f'- 活动：{album.get("title", "HackFlows S1")}；日期：{album.get("event_date", "未标注")}；地点：{album.get("city", "未标注")}',
        f"- 样本数：{len(rows)}；来源：公开相册 `{BASE}/` 的 `preview_url`；抓取上限：{MAX_PHOTOS} 张",
        f"- 本地闭眼阈值：`eyeBlinkLeft` / `eyeBlinkRight` 任一值 ≥ `{BLINK_THRESHOLD:.2f}`（与 `backend/pipeline/core.py` 一致）",
        "- `饱和占比`：像素 HSV 饱和度 ≥ 0.65 且亮度 ≥ 90/255 的面积比例；`舞台光`提示阈值为占比 ≥ 18%。",
        "- 相似度使用本地管线 dHash 的汉明距离；疑似连拍组要求距离 ≤ 6/64 且拍摄时间差 ≤ 7 分钟。预览图经 JPEG 转存，保持解码后的原始比例；非原始相机文件。",
        "",
        "| 编号 | 尺寸 | 方向 | 人脸 | 最高眨眼分 | 亮度 L | 暗部占比 | 高饱和占比 | 锐度 | 最近相似度 | 推荐归类 |",
        "| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows:
        metrics = row.get("metrics") or {}
        blink = row.get("max_blink_score")
        blink_text = f"{blink:.3f}" if blink is not None else "N/A"
        similarity = row.get("nearest_similarity")
        similarity_text = f"{similarity:.3f}" if similarity is not None else "N/A"
        recommendation = _recommend(row, burst_ids, sharp_median)
        lines.append(
            f'| {row["filename"]} | {row["width"]}×{row["height"]} | {row["orientation"]} '
            f'| {row.get("faces_count", 0)} | {blink_text} | {metrics.get("mean_luminance", 0):.1f} '
            f'| {metrics.get("dark_fraction", 0):.1%} | {row.get("stage_saturation_fraction", 0):.1%} '
            f'| {metrics.get("laplacian_variance", 0):.1f} | {similarity_text} | {recommendation} |'
        )
    lines.extend(["", "## 自动精选数量", ""])
    lines.extend(f"- {title}：{len(photos)} 张" for title, photos in candidate_groups)
    (DIRECTOR / "manifest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _analyze(rows: list[dict[str, Any]]) -> None:
    _log(f"开始调用本地 fast_analyze 和离线 FaceLandmarker：{len(rows)} 张")
    for index, row in enumerate(rows, start=1):
        result = fast_analyze(Path(row["path"]), include_faces=True)
        metrics = result["metrics"]
        detection = result.get("face_detection") or {}
        faces = detection.get("faces") or []
        scores = [
            float(score)
            for face in faces
            for score in (face.get("eyeBlinkLeft"), face.get("eyeBlinkRight"))
            if score is not None and math.isfinite(float(score))
        ]
        row["metrics"] = metrics
        row["duplicate_hint"] = result.get("duplicate_hint")
        row["face_detection"] = detection
        row["faces_count"] = len(faces)
        row["max_blink_score"] = max(scores) if scores else None
        row["closed_eye_face_count"] = len(detection.get("closed_eye_boxes") or [])
        row["stage_light"] = row["stage_saturation_fraction"] >= STAGE_SATURATION_THRESHOLD
        if index % 10 == 0 or index == len(rows):
            _log(f"已分析 {index}/{len(rows)}")


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    DIRECTOR.mkdir(parents=True, exist_ok=True)
    timeout = httpx.Timeout(18.0, connect=7.0)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        album, metadata = _get_photos(client)
        _log(f"相册返回 {len(metadata)} 张记录，上限 {MAX_PHOTOS} 张，开始下载公开预览")
        fetched: dict[str, tuple[dict[str, Any], bytes]] = {}
        skipped: list[dict[str, str]] = []
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(_fetch_preview, client, photo) for photo in metadata]
            for future in as_completed(futures):
                photo, content, error = future.result()
                photo_id = str(photo.get("id") or photo.get("original_name") or "")
                if content is None:
                    skipped.append({"id": photo_id, "reason": error or "unknown"})
                else:
                    fetched[photo_id] = (photo, content)

    ordered = sorted(fetched.values(), key=lambda pair: (_shot_time(pair[0]), str(pair[0].get("id"))))
    rows: list[dict[str, Any]] = []
    for photo, content in ordered:
        try:
            image, saturation_fraction = _prepare_photo(photo, content)
        except ValueError as exc:
            skipped.append({"id": str(photo.get("id")), "reason": str(exc)})
            continue
        except Exception as exc:
            skipped.append({"id": str(photo.get("id")), "reason": f"{type(exc).__name__}: {exc}"})
            continue

        filename = f"HF_{len(rows) + 1:03d}.jpg"
        path = RAW / filename
        image.save(path, format="JPEG", quality=94, optimize=True)
        rows.append(
            {
                "filename": filename,
                "path": str(path),
                "source_id": photo.get("id"),
                "source_name": photo.get("original_name"),
                "source_url": urljoin(f"{SITE}/", photo.get("preview_url") or photo.get("thumb_url") or ""),
                "shot_at": photo.get("shot_at"),
                "width": image.width,
                "height": image.height,
                "orientation": "横" if image.width >= image.height else "竖",
                "stage_saturation_fraction": saturation_fraction,
                "source_metadata": {
                    "width": photo.get("width"),
                    "height": photo.get("height"),
                    "face_count": photo.get("face_count"),
                },
            }
        )

    _analyze(rows)
    bursts = _find_bursts(rows)
    for row_index, row in enumerate(rows):
        distances = [
            _hamming(row["duplicate_hint"], other["duplicate_hint"])
            for other_index, other in enumerate(rows)
            if other_index != row_index and row.get("duplicate_hint") and other.get("duplicate_hint")
        ]
        row["nearest_similarity"] = (64 - min(distances)) / 64 if distances else None
    for group_index, group in enumerate(bursts, start=1):
        for row_index in group:
            rows[row_index]["burst_group"] = f"B{group_index:02d}"

    candidate_groups = _candidate_groups(rows, bursts)
    contact_files = _contact_sheets(rows)
    candidate_file = _top_candidates(candidate_groups)
    _write_manifest(album, rows, bursts, candidate_groups)

    successful = [row for row in rows if (row.get("face_detection") or {}).get("status") == "available"]
    face_photos = sum(row.get("faces_count", 0) > 0 for row in successful)
    total_faces = sum(row.get("faces_count", 0) for row in successful)
    blink_photos = sum(row.get("closed_eye_face_count", 0) > 0 for row in successful)
    blink_faces = sum(row.get("closed_eye_face_count", 0) for row in successful)
    report = {
        "source": f"{BASE}/",
        "album": album,
        "count": len(rows),
        "face_model_status": "available" if len(successful) == len(rows) else "partial_or_failed",
        "face_successful_images": len(successful),
        "images_with_detected_faces": face_photos,
        "total_detected_faces": total_faces,
        "images_with_closed_eye_hits": blink_photos,
        "closed_eye_face_hits": blink_faces,
        "blink_threshold": BLINK_THRESHOLD,
        "burst_groups": [
            {
                "group": f"B{index:02d}",
                "files": [rows[row_index]["filename"] for row_index in group],
            }
            for index, group in enumerate(bursts, start=1)
        ],
        "skipped": skipped,
        "photos": rows,
    }
    (OUT / "analysis.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )

    print(f"抓到 {len(rows)} 张；下载/过滤跳过 {len(skipped)} 条。")
    print(
        f"MediaPipe: {len(successful)}/{len(rows)} 张推理成功，"
        f"{face_photos} 张检出人脸、共 {total_faces} 张脸；"
        f"闭眼阈值命中 {blink_photos} 张照片、{blink_faces} 张脸 "
        f"(阈值 {BLINK_THRESHOLD:.2f})。"
    )
    print(f"输出目录：{DIRECTOR}")
    print("生成文件：" + ", ".join([*contact_files, candidate_file, "manifest.md"]))
    return 0 if rows else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"抓取失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
