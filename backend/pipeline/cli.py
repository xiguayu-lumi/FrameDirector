"""Command line entry points for the local photo pipeline."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .service import PhotoPipeline, export_photo_xmp, record_feedback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    watch = commands.add_parser("watch", help="Watch an incoming hot folder.")
    watch.add_argument("--incoming", default="incoming_photos")
    watch.add_argument("--work-dir", default="data/photos")
    process = commands.add_parser("process", help="Process one real image.")
    process.add_argument("--image", required=True)
    process.add_argument("--work-dir", default="data/photos")
    feedback = commands.add_parser("feedback", help="Persist an explicit review decision and memory rule.")
    feedback.add_argument("--photo-id", required=True)
    feedback.add_argument("--decision", choices=("approve", "reject"), required=True)
    feedback.add_argument("--reason", required=True)
    feedback.add_argument("--actor", default="photographer")
    xmp = commands.add_parser("xmp", help="Export an Adobe XMP sidecar.")
    xmp.add_argument("--photo-id", required=True)
    xmp.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "watch":
            asyncio.run(PhotoPipeline(incoming_dir=args.incoming, work_dir=args.work_dir).watch())
            return 0
        if args.command == "process":
            result = asyncio.run(PhotoPipeline(work_dir=args.work_dir).process(args.image))
        elif args.command == "feedback":
            result = record_feedback(args.photo_id, args.decision, args.reason, actor=args.actor)
        else:
            result = export_photo_xmp(args.photo_id, args.image)
        sys.stdout.write(json.dumps({"ok": True, "result": result}, ensure_ascii=False, allow_nan=False) + "\n")
        return 0
    except Exception as exc:
        sys.stdout.write(json.dumps(
            {"ok": False, "error": {"code": type(exc).__name__.upper(), "message": str(exc)}},
            ensure_ascii=False,
        ) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
