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
        stream = getattr(sys.stdin, "buffer", None)
        raw = stream.read().decode("utf-8-sig") if stream is not None else sys.stdin.read()
    except UnicodeDecodeError as exc:
        raise SkillError("INVALID_ENCODING", "stdin JSON must be encoded as UTF-8.") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SkillError("INVALID_JSON", exc.msg) from exc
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


def _emit(value: dict[str, Any]) -> None:
    output = (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(output.decode("utf-8"))
    else:
        stream.write(output)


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
    overwrite = args.overwrite if args.overwrite is not None else payload.get("overwrite")
    if overwrite is not None and not isinstance(overwrite, bool):
        raise SkillError("INVALID_INPUT", "overwrite must be a JSON boolean when supplied.")
    output_value = args.output_path or payload.get("output_path")
    output_is_default = output_value is None
    if output_value is None:
        output = Path("data/photos/previews") / f"{source.stem}.rescued.jpg"
        output = output.resolve()
    elif isinstance(output_value, str) and output_value.strip():
        output = Path(output_value).expanduser().resolve()
    else:
        raise SkillError("INVALID_OUTPUT", "output_path must be a nonempty path.")
    if output == source:
        raise SkillError("SOURCE_OUTPUT_COLLISION", "output_path must differ from the source.")
    log_path = output.with_suffix(output.suffix + ".rescue.json")
    # The default preview location is deterministic and safe to reuse. An explicit
    # output_path is preserved by default and only replaced when overwrite is set.
    reuse = output_is_default or overwrite
    if output.exists():
        if not reuse or output.is_dir():
            raise SkillError("OUTPUT_CONFLICT", f"Output already exists: {output}")
        output.unlink(missing_ok=True)
    if log_path.exists():
        if not reuse or log_path.is_dir():
            raise SkillError("OUTPUT_CONFLICT", f"Rescue log already exists: {log_path}")
        log_path.unlink(missing_ok=True)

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
    parser.add_argument("--json-file", dest="json_file", help="Read one UTF-8 JSON object from a file.")
    parser.add_argument("--image")
    parser.add_argument("--stage")
    parser.add_argument("--output-path")
    parser.add_argument("--overwrite", action="store_true", default=None)
    try:
        args = parser.parse_args(argv)
        payload: dict[str, Any] = {}
        if args.json_file:
            payload.update(read_json_file(args.json_file))
        if args.json_stdin:
            payload.update(_payload(args.json_stdin))
        result = run(args, payload)
        _emit({"ok": True, "skill": "photo-rescuer", "result": result})
        return 0
    except SkillError as exc:
        _emit({"ok": False, "skill": "photo-rescuer", "error": {"code": exc.code, "message": str(exc)}})
        return 2
    except Exception as exc:
        _emit({"ok": False, "skill": "photo-rescuer", "error": {"code": "INTERNAL_ERROR", "message": str(exc)}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
