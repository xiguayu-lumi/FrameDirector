#!/usr/bin/env python3
"""Create a gated, non-destructive v2 live-preview rescue copy."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class SkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SkillError("ARGUMENT_ERROR", message)


def _hash(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _payload(enabled: bool) -> dict[str, Any]:
    if not enabled:
        return {}
    try:
        value = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", exc.msg) from exc
    if not isinstance(value, dict):
        raise SkillError("INVALID_INPUT", "JSON stdin must contain one object.")
    return value


def run(args: argparse.Namespace, payload: dict[str, Any]) -> dict[str, Any]:
    image_value = args.image or payload.get("image")
    if not isinstance(image_value, str) or not image_value.strip():
        raise SkillError("INVALID_INPUT", "image must be a local image path.")
    source = Path(image_value).expanduser().resolve()
    if not source.is_file():
        raise SkillError("IMAGE_NOT_FOUND", str(source))
    stage = args.stage if args.stage is not None else payload.get("stage")
    if stage is not None and (not isinstance(stage, str) or not stage.strip()):
        raise SkillError("INVALID_STAGE", "stage must be a nonempty string.")
    output_value = args.output_path or payload.get("output_path")
    if output_value is None:
        output = Path("data/photos/previews") / f"{source.stem}.rescued.jpg"
        output = output.resolve()
    elif isinstance(output_value, str) and output_value.strip():
        output = Path(output_value).expanduser().resolve()
    else:
        raise SkillError("INVALID_OUTPUT", "output_path must be a nonempty path.")
    if output == source:
        raise SkillError("SOURCE_OUTPUT_COLLISION", "output_path must differ from the source.")
    if output.exists():
        raise SkillError("OUTPUT_CONFLICT", f"Output already exists: {output}")

    try:
        from backend.pipeline.core import rescue_preview

        source_hash = _hash(source)
        output.parent.mkdir(parents=True, exist_ok=True)
        result = rescue_preview(source, output)
        if not result["rescued"]:
            return {
                "source": str(source),
                "source_sha1": source_hash,
                "stage": stage,
                **result,
                "source_modified": False,
            }
        result["source_sha1"] = source_hash
        result["output_sha1"] = _hash(output)
        result["stage"] = stage
        result["source_modified"] = False
        log_path = output.with_suffix(output.suffix + ".rescue.json")
        if log_path.exists():
            output.unlink(missing_ok=True)
            raise SkillError("OUTPUT_CONFLICT", f"Rescue log already exists: {log_path}")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".rescue-log-", suffix=".json", dir=output.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
            os.replace(temporary, log_path)
        finally:
            temporary.unlink(missing_ok=True)
        return {"source": str(source), "output": str(output), "log_path": str(log_path), **result}
    except SkillError:
        raise
    except ImportError as exc:
        raise SkillError("DEPENDENCY_MISSING", str(exc)) from exc
    except Exception as exc:
        raise SkillError("RESCUE_FAILED", f"{type(exc).__name__}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--json-stdin", action="store_true")
    parser.add_argument("--image")
    parser.add_argument("--stage")
    parser.add_argument("--output-path")
    try:
        args = parser.parse_args(argv)
        result = run(args, _payload(args.json_stdin))
        sys.stdout.write(json.dumps({"ok": True, "skill": "photo-rescuer", "result": result}, ensure_ascii=False, allow_nan=False) + "\n")
        return 0
    except SkillError as exc:
        sys.stdout.write(json.dumps({"ok": False, "skill": "photo-rescuer", "error": {"code": exc.code, "message": str(exc)}}, ensure_ascii=False) + "\n")
        return 2
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "skill": "photo-rescuer", "error": {"code": "INTERNAL_ERROR", "message": str(exc)}}, ensure_ascii=False) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
