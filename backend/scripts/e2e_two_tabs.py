"""End-to-end smoke test over real HTTP/SSE: two 'tabs' + a late joiner on the same thread.

Run:  uv run python scripts/e2e_two_tabs.py   (starts its own uvicorn on port 8765, demo model)
"""

import asyncio
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/e2e.db")
os.environ["AGENT_MODEL"] = "demo"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

BASE = "http://127.0.0.1:8765"


async def tab(name: str, thread_id: str, log: list[tuple[float, str, str]]) -> str:
    """Consume the SSE stream until the run's final snapshot; return the assistant text."""
    text, ended = "", False
    async with httpx.AsyncClient(timeout=None) as c:
        async with c.stream("GET", f"{BASE}/api/threads/{thread_id}/events") as r:
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:])
                log.append((time.perf_counter(), name, ev["type"]))
                if ev["type"] == "TEXT_MESSAGE_CONTENT" and not ev["messageId"].startswith("u-"):
                    text += ev["delta"]
                if ev["type"] in ("RUN_FINISHED", "RUN_ERROR"):
                    ended = True
                elif ended and ev["type"] == "MESSAGES_SNAPSHOT":
                    return text
    return text


async def main() -> None:
    server = uvicorn.Server(uvicorn.Config("app.main:app", port=8765, log_level="warning"))
    serve = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)

    async with httpx.AsyncClient(base_url=BASE) as c:
        thread_id = (await c.post("/api/threads")).json()["id"]
        log: list[tuple[float, str, str]] = []
        a = asyncio.create_task(tab("A", thread_id, log))
        b = asyncio.create_task(tab("B", thread_id, log))
        await asyncio.sleep(0.5)

        r = await c.post(f"/api/threads/{thread_id}/runs", json={"message": "hello from tab A", "message_id": "u-1"})
        assert r.status_code == 202, r.text
        r2 = await c.post(f"/api/threads/{thread_id}/runs", json={"message": "concurrent"})
        assert r2.status_code == 409, r2.text

        await asyncio.sleep(1.0)  # mid-answer
        late = asyncio.create_task(tab("LATE", thread_id, log))
        ta, tb, tl = await asyncio.wait_for(asyncio.gather(a, b, late), 30)

        assert ta and ta == tb == tl, (ta, tb, tl)
        first_a = next(t for t, n, ty in log if n == "A" and ty == "TEXT_MESSAGE_CONTENT")
        first_b = next(t for t, n, ty in log if n == "B" and ty == "TEXT_MESSAGE_CONTENT")
        last = max(t for t, n, ty in log if ty == "TEXT_MESSAGE_CONTENT")
        print(f"OK: {len(ta)} chars streamed identically to A, B and LATE joiner")
        print(f"  first token skew A/B: {abs(first_a - first_b) * 1000:.1f} ms; stream duration {last - first_a:.2f}s")
        print("  409 on concurrent run: OK")
        threads = (await c.get("/api/threads")).json()
        print(f"  persisted title: {threads[0]['title']!r}")

    server.should_exit = True
    await serve


asyncio.run(main())
