---
name: gallery-publisher
description: Record an explicit operator approve or reject decision for verified local images without uploading or publishing them.
---

# Gallery Publisher

Record an explicit human decision for each named image. This Skill is an approval-state writer only: `approve` does not upload a file, expose a gallery, or mark an image published.

## Input

Required: one or more `images`, `status_file`, and an explicit `decision` of `approve` or `reject`. Each image must be a readable local image. Relative paths resolve from the project root.

Optional: `actor` and `reason`. Supply the authenticated operator as `actor` when the caller knows it; the script does not invent an identity.

All requested images are validated before the status file is changed. One invalid image leaves the status record untouched.

## Output

Success JSON includes the decision records, each image's resolved path and SHA-256, the status-file path, and `publication_performed: false`. The JSON status file uses schema version 1 and appends decisions to a `decisions` history while preserving unrelated top-level fields. Both `published` and `publication_enabled` remain `false`. A sibling `.lock` file coordinates concurrent status updates.

## CLI

```powershell
python skills/gallery-publisher/run.py --image samples/photo.jpg --status-file operations/gallery-status.json --decision approve --actor operator-17
```

```powershell
'{"images":["samples/photo.jpg"],"status_file":"operations/gallery-status.json","decision":"reject","reason":"Duplicate frame"}' |
  python skills/gallery-publisher/run.py --json-stdin
```

Repeat `--image` to record one decision for multiple photos. A decision is never inferred from image content or an earlier state.

## FastAPI

Invoke using an argument array and JSON stdin, with the project root as `cwd`:

```python
proc = await asyncio.create_subprocess_exec(
    sys.executable, "skills/gallery-publisher/run.py", "--json-stdin",
    cwd=project_root,
    stdin=asyncio.subprocess.PIPE,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
)
stdout, stderr = await proc.communicate(json.dumps(payload).encode("utf-8"))
response = json.loads(stdout)
```

Keep the return code and stderr. The API layer should pass its authenticated operator in `actor`; never translate an absent decision into approval.

## Failure behavior

Each invocation emits one JSON object. Errors return `ok: false`, an error code, and nonzero exit status. Invalid decisions, missing dependencies, undecodable images, malformed or publication-enabled status files, and filesystem errors do not produce a success response. No code path uploads or publishes images.
