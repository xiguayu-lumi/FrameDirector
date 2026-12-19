---
name: photo-rescuer
description: Apply a bounded exposure or detail adjustment to a real local photo, save a separate copy, and record source/output hashes and pixel measurements.
---

# Photo Rescuer

The v2 event pipeline uses bounded OpenCV L-channel CLAHE and gated a/b gray-world correction, writes only a separate live-preview copy, and runs one numeric Critic gate. The source is never changed. The standalone legacy CLI is retained for compatibility; use the pipeline workflow for v2 decisions.

## Input

Required: `image`, a readable Pillow-supported image path. Relative paths resolve from the project root.

Optional: `stage` (the activity phase associated with the image), `mode` (`exposure`, `detail`, or `both`; default `both`), `strength` from `0` through `1` (default `0.35`), `output_path`, `output_dir`, and `overwrite` (default `false`). `output_path` and `output_dir` are mutually exclusive. By default the copy goes in a `rescued` folder beside the source, named with its processing mode. Animated images are rejected.

`exposure` uses Pillow histogram autocontrast with the selected cutoff. `detail` applies a bounded unsharp mask with radius scaled to image dimensions. `both` applies those two operations in that order. Transparent images retain their alpha channel.

The v2 rescue operation is run automatically for `RESCUE` triage candidates:

```powershell
python -m backend.pipeline.cli process --image incoming_photos/photo.jpg
```

It refuses extreme exposure and severe blur, skips white balance in saturated stage lighting, and emits an independent preview only when measured Laplacian sharpness increases by at least five percent after its single Critic pass.

## Output

Success JSON returns the source and output paths and SHA-1 hashes, associated activity stage, selected processing mode and strength, operations performed, pixel count changed by processing, and measured before/after luminance and Laplacian variance. A `.rescue.json` sidecar records the same provenance and confirms `source_modified: false`.

## CLI

```powershell
python skills/photo-rescuer/run.py --image samples/photo.jpg --stage ceremony --mode both --strength 0.35
```

```powershell
'{"image":"samples/photo.jpg","stage":"ceremony","mode":"exposure","output_dir":"operations/rescued"}' |
  python skills/photo-rescuer/run.py --json-stdin
```

Use `--output-path` for an exact destination. Explicit outputs fail by default; `--overwrite` explicitly permits replacement of the output image and its sidecar. The default preview path (`data/photos/previews/<stem>.rescued.jpg`) is deterministic and can be reused safely without `--overwrite`. Pass `--json-file <path>` to read a UTF-8 JSON object from a file (avoids PowerShell 5.1 pipe corruption of Chinese text).

## FastAPI

Invoke with an argument array and JSON stdin. For example:

```python
proc = await asyncio.create_subprocess_exec(
    sys.executable, "skills/photo-rescuer/run.py", "--json-stdin",
    cwd=project_root,
    stdin=asyncio.subprocess.PIPE,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)
stdout, stderr = await proc.communicate(json.dumps(payload).encode("utf-8"))
response = json.loads(stdout)
```

Preserve the return code and stderr. Do not use a shell to construct the invocation.

## Failure behavior

Each invocation writes one JSON object. A failure returns `ok: false`, a stable error code, and a nonzero exit status. Missing Pillow, invalid activity stage or mode, invalid strength, undecodable/animated input, source/output path collision, and output conflicts fail explicitly. The source is never a valid output destination.
