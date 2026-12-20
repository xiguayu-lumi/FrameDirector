"""Seed only the launcher's disposable database, before accepting traffic."""
import asyncio
import io
import os
import random

import httpx
from generate_test_photos import STAGES, _make_scene


def sample(index):
    image = _make_scene(random.Random(400 + index), STAGES[index % 5][0])
    if index >= 5:
        image = image.crop((190, 90, 610, 595))
    output = io.BytesIO()
    image.save(output, "JPEG", quality=92)
    return output.getvalue()


async def seed(app):
    from backend.storage.db import database
    stages = [dict(id=key, name=name, start=f"{14+i}:00", end=f"{15+i}:00")
              for i, (key, name) in enumerate(STAGES)]
    headers = {"X-Director-Key": os.getenv("DIRECTOR_ACCESS_KEY", "")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://localhost", headers=headers) as client:
        async def post(path, **kwargs):
            response = await client.post("/api/" + path, **kwargs)
            return response.raise_for_status().json()

        await post("session/initialize", json={"event_name": "山野婚礼 · 夏日花园",
                                              "agenda": {"stages": stages}})
        ids = []
        for i in range(10):
            frame = await asyncio.to_thread(sample, i)
            result = await post("photos/upload", files={"file": (f"garden-{i}.jpg", frame, "image/jpeg")})
            ids.append(result["photo_id"])
        async with asyncio.timeout(90):
            while True:
                rows = (await client.get("/api/photos")).raise_for_status().json()["items"]
                states = {row["id"]: row["state"] for row in rows}
                if any(state in {"FAILED", "REJECT"} for state in states.values()):
                    raise RuntimeError(f"Demo image processing failed: {states}")
                if all(states.get(pid) == "PENDING_REVIEW" for pid in ids):
                    break
                await asyncio.sleep(.2)
        # Source labels come from the generator, never from a model prediction.
        with database() as db:
            db.executemany("UPDATE photos SET stage_id=? WHERE id=?",
                           [(stages[i % 5]["id"], pid) for i, pid in enumerate(ids)])
        for pid in ids[:5]:
            await post(f"photos/{pid}/decision", json={"decision": "approve", "reason": "合成样片演示"})
            await post(f"photos/{pid}/publish", json={"expected_state": "APPROVED"})
        print("Demo ready: 5 stages, 5 published, 5 pending review.", flush=True)
