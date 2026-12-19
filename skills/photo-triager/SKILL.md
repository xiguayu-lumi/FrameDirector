---
name: photo-triager
description: Measure exposure, luminance contrast, and edge sharpness directly from a local photo and report when no learned model is configured.
---

# Photo Triager

Compute objective, reproducible image measurements from one real local image. For the full v2 workflow, including SQLite lifecycle events, memory-aware VLM triage, blink alerts, and asynchronous processing, use `backend.pipeline`.

## Input

Required: `image`, a readable local image path. Supported formats are those Pillow can decode in the installed environment. Relative paths resolve from the project root.

## Output

Success JSON includes the resolved image path, SHA-256, oriented dimensions, raw luminance and clipping measurements, and a Laplacian variance with its sampling dimensions. Exposure pixel counts use documented luminance cutoffs; they are counts, not scores or verdicts.

This standalone measurement command does not assign a numeric quality score. The pipeline reports model status and local fallback explicitly; it does not fabricate VLM classifications.

## CLI

```powershell
python skills/photo-triager/run.py --image samples/photo.jpg
```

Run the v2 end-to-end local processor for one file:

```powershell
python -m backend.pipeline.cli process --image incoming_photos/photo.jpg
```

Watch a hot folder. A file is processed after two size checks one second apart:

```powershell
python -m backend.pipeline.cli watch --incoming incoming_photos
```

FaceLandmarker uses `models/face_landmarker.task` offline and reports an explicit unavailable status when the wheel or model cannot be loaded. Fast local events are committed before the VLM request.

```powershell
'{"image":"samples/photo.jpg"}' |
  python skills/photo-triager/run.py --json-stdin
```

Pass `--json-file <path>` to read a UTF-8 JSON object from a file (avoids PowerShell 5.1 pipe corruption of Chinese text).

## FastAPI

Invoke with an argument array, `cwd=project_root`, and JSON on stdin:

```python
proc = await asyncio.create_subprocess_exec(
    sys.executable, "skills/photo-triager/run.py", "--json-stdin",
    cwd=project_root,
    stdin=asyncio.subprocess.PIPE,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)
stdout, stderr = await proc.communicate(json.dumps(payload).encode("utf-8"))
response = json.loads(stdout)
```

Retain the subprocess return code and stderr. Do not dispatch the request through a shell.

## Failure behavior

Each invocation writes one JSON object to stdout. Failures use `ok: false`, a stable `error.code`, and nonzero exit status. Invalid input, missing dependencies, unreadable files, unsupported encodings, and corrupt images return errors; none produce fabricated metrics.
