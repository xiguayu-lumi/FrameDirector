---
name: gallery-publisher
description: Record an explicit operator approve or reject decision for verified local images, close the memory loop with a traceable rule ID and /init mirror entry, and generate an event retrospective from conflicts, rearrangements, blink reports, rescue results, and approval preferences without uploading or publishing images.
---

# Gallery Publisher

Record an explicit human decision for each named image. This Skill is an approval-state writer only: `approve` does not upload a file, expose a gallery, or mark an image published.

Each decision also closes the memory loop: it generates a UUID `memory_rule_id`, writes one structured rule to `memory_file` (default `memory/memory_rules.json`), and appends a line to the `/init` Markdown mirror (default `memory/ASTUDIO_INIT.md`) inside the `framedirector-memory` block. The output includes a `memory` trace whose `read_ids` and `written_id` make it clear which memory entries were read and written this time.

## Input

Required: one or more `images`, `status_file`, and an explicit `decision` of `approve` or `reject`. Each image must be a readable local image. Relative paths resolve from the project root.

Optional: `actor` and `reason`. Supply the authenticated operator as `actor` when the caller knows it; the script does not invent an identity. `memory_file` and `memory_mirror` override the default structured store and `/init` mirror paths.

For `action: "wrap_up"`, `status_file` is required; optional sources are `operation_dir` (an event-planner operation directory, read for conflict cards and patches), `blink_report`, `rescue_report`, `event_name`, `output_dir`, `memory_file`, `memory_mirror`, and `remember` (a list of lessons written back to structured storage and the `/init` mirror).

All requested images are validated before the status file is changed. One invalid image leaves the status record untouched.

## Output

Success JSON includes the decision records, each image's resolved path and SHA-256, the status-file path, a `memory` trace (`read_ids`, `written` with `rule_id`/`revision`/`markdown`), and `publication_performed: false`. Each decision record also carries `memory_rule_id` and `memory_trace` for traceability. The JSON status file uses schema version 1 and appends decisions to a `decisions` history while preserving unrelated top-level fields. Both `published` and `publication_enabled` remain `false`. A sibling `.lock` file coordinates concurrent status updates.

The `wrap_up` action returns a `summary` of decisions, conflicts, patches, blink alerts, and rescue hit rate, plus a Markdown `markdown` note assembled from the supplied sources. It writes `wrap_up.md` and `wrap_up.json` to `output_dir`, and `remember` entries are persisted as memory rules with their own `rule_id`. Missing data sources are reported as `not_provided` instead of being estimated.

## CLI

```powershell
python skills/gallery-publisher/run.py --image samples/photo.jpg --status-file operations/gallery-status.json --decision approve --actor operator-17
```

```powershell
python skills/gallery-publisher/run.py --action wrap_up --status-file operations/gallery-status.json --operation-dir operations/spring-forum --blink-report blink.json --rescue-report rescue.json --remember "Lock the plan before resolving flash+low-light blockers."
```

```powershell
'{"images":["samples/photo.jpg"],"status_file":"operations/gallery-status.json","decision":"reject","reason":"Duplicate frame"}' |
  python skills/gallery-publisher/run.py --json-stdin
```

Repeat `--image` to record one decision for multiple photos. A decision is never inferred from image content or an earlier state. Pass `--json-file <path>` to read a UTF-8 JSON object from a file (avoids PowerShell 5.1 pipe corruption of Chinese text).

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
