"""Stress test: N simulated laptops + dashboard users + CRM polling against a running backend.

Each simulated agent does what Monitor.Service does, faster than production (--speedup):
  register -> WebSocket (ping) -> heartbeat -> activity batches -> screenshots -> a lock report + unlock request.
Measures latency percentiles and errors per endpoint, WebSocket stability, config-push fan-out time, and a
registration burst. Works against a dev server (fake CRM, dev endpoints) — never point it at production.

    python loadtest/stress.py --base-url http://127.0.0.1:8765 --agents 200 --duration 180 --speedup 8
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import random
import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import websockets
from PIL import Image, ImageDraw

STATS: dict[str, list[float]] = defaultdict(list)
ERRORS: dict[str, list[str]] = defaultdict(list)
WS = {"connected": 0, "drops": 0, "messages": 0}
CONFIG_SEEN: dict[int, float] = {}


def now() -> datetime:
    return datetime.now(UTC)


async def timed(name: str, coro):
    t = time.perf_counter()
    try:
        r = await coro
        STATS[name].append((time.perf_counter() - t) * 1000)
        if r.status_code >= 400:
            ERRORS[name].append(f"{r.status_code} {r.text[:120]}")
        return r
    except Exception as e:  # noqa: BLE001
        STATS[name].append((time.perf_counter() - t) * 1000)
        ERRORS[name].append(f"{type(e).__name__}: {e}"[:160])
        return None


def make_jpeg(seed: int) -> bytes:
    """~1920x1080 screenshot-like JPEG (roughly 100-250 KB)."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (1920, 1080), (rnd.randint(0, 80), rnd.randint(0, 80), rnd.randint(60, 160)))
    d = ImageDraw.Draw(img)
    for _ in range(300):
        x, y = rnd.randint(0, 1900), rnd.randint(0, 1060)
        d.rectangle([x, y, x + rnd.randint(20, 400), y + rnd.randint(8, 30)], fill=tuple(rnd.randint(0, 255) for _ in range(3)))
        d.text((x, y), "lorem ipsum dolor sit amet " * 2, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


class Agent:
    def __init__(
        self, idx: int, base: str, token: str, device_id: int, client: httpx.AsyncClient, speedup: float, shots: list[bytes]
    ):
        self.idx, self.base, self.token, self.device_id = idx, base, token, device_id
        self.c, self.speedup, self.shots = client, speedup, shots
        self.h = {"Authorization": f"Device {token}"}

    async def run(self, until: float) -> None:
        await asyncio.sleep(random.uniform(0, 5))  # spread start like real laptops
        await asyncio.gather(self.ws_loop(until), self.http_loop(until))

    async def ws_loop(self, until: float) -> None:
        url = self.base.replace("http", "ws", 1) + "/ws/agent"
        while time.time() < until:
            try:
                async with websockets.connect(url, additional_headers=self.h, open_timeout=20, ping_interval=None) as ws:
                    WS["connected"] += 1
                    try:
                        await self._pump(ws, until)
                    finally:
                        WS["connected"] -= 1
                    return
            except Exception as e:  # noqa: BLE001
                WS["drops"] += 1
                ERRORS["ws"].append(f"{type(e).__name__}: {e}"[:160])
                await asyncio.sleep(2)

    async def _pump(self, ws, until: float) -> None:
        next_ping = time.time() + 30 / self.speedup
        while time.time() < until:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, next_ping - time.time()))
                WS["messages"] += 1
                msg = json.loads(raw)
                if msg.get("type") == "config.updated" and self.device_id not in CONFIG_SEEN:
                    CONFIG_SEEN[self.device_id] = time.time()
            except TimeoutError:
                await ws.send('{"type":"ping"}')
                next_ping = time.time() + 30 / self.speedup

    async def http_loop(self, until: float) -> None:
        s = self.speedup
        hb_every, ev_every, shot_every = 120 / s, 120 / s, 600 / s
        next_hb = next_ev = time.time() + random.uniform(0, hb_every)
        next_shot = time.time() + random.uniform(0, shot_every)
        locked = False
        while time.time() < until:
            t = time.time()
            if t >= next_hb:
                await timed(
                    "heartbeat", self.c.post("/api/agent/heartbeat", headers=self.h, json={"tray_alive": True, "queue_len": 0})
                )
                next_hb = t + hb_every
            if t >= next_ev:
                end = now()
                events = []
                for k in range(12):  # 12 merged spans per 2-minute batch
                    st = end - timedelta(seconds=120 - k * 10)
                    events.append(
                        {
                            "source": "app",
                            "started_at": st.isoformat(),
                            "ended_at": (st + timedelta(seconds=10)).isoformat(),
                            "app_name": random.choice(["code.exe", "chrome.exe", "teams.exe", "excel.exe"]),
                            "window_title": f"window {k}",
                            "is_idle": k == 11,
                        }
                    )
                    if k % 3 == 0:
                        events.append(
                            {
                                "source": "web",
                                "started_at": st.isoformat(),
                                "ended_at": (st + timedelta(seconds=10)).isoformat(),
                                "domain": random.choice(["github.com", "youtube.com", "docs.google.com"]),
                            }
                        )
                await timed("events", self.c.post("/api/agent/events", headers=self.h, json={"events": events}))
                next_ev = t + ev_every
            if t >= next_shot:
                await timed(
                    "screenshot",
                    self.c.post(
                        "/api/agent/screenshots",
                        headers=self.h,
                        data={"taken_at": now().isoformat(), "monitor_count": "1"},
                        files={"file": ("s.jpg", self.shots[self.idx % len(self.shots)], "image/jpeg")},
                    ),
                )
                next_shot = t + shot_every
            if not locked and self.idx % 10 == 0 and t > until - 60:  # 10% of laptops get locked near the end
                locked = True
                r = await timed(
                    "lock-event",
                    self.c.post(
                        "/api/agent/lock-events",
                        headers=self.h,
                        json={"closed_at": (now() - timedelta(minutes=40)).isoformat(), "reopened_at": now().isoformat()},
                    ),
                )
                if r is not None and r.status_code == 200 and r.json().get("action") == "lock":
                    await timed(
                        "unlock-request",
                        self.c.post(
                            "/api/agent/unlock-requests",
                            headers=self.h,
                            json={"lock_event_id": r.json()["lock_event_id"], "reason_code": "meeting"},
                        ),
                    )
            await asyncio.sleep(0.2)


async def dashboard_users(base: str, token: str, until: float, users: int = 5) -> None:
    async def one(u: int) -> None:
        async with httpx.AsyncClient(base_url=base, timeout=60, headers={"Authorization": f"Bearer {token}"}) as c:
            today = datetime.now().date().isoformat()
            while time.time() < until:
                await timed("dash:live-status", c.get("/api/admin/live-status"))
                emp = f"LT-{random.randint(0, 199):03d}"
                await timed("dash:daily-report", c.get("/api/admin/reports/daily", params={"employee_id": emp, "date": today}))
                await timed("dash:timeline", c.get("/api/admin/timeline", params={"employee_id": emp, "date": today}))
                await timed("dash:unlock-requests", c.get("/api/admin/unlock-requests"))
                await asyncio.sleep(2)

    await asyncio.gather(*(one(u) for u in range(users)))


async def crm_traffic(base: str, until: float, people: int) -> None:
    """Punch/break events trickling in like a real office (fake CRM, polled by the server)."""
    async with httpx.AsyncClient(base_url=base, timeout=60) as c:
        while time.time() < until:
            i = random.randint(0, people - 1)
            ev = random.choice(["break_start", "break_end"])
            await timed(
                "crm:event+poll",
                c.post("/api/dev/crm/events", json={"employee_id": f"LT-{i:03d}", "event": ev, "break_type": "tea"}),
            )
            await asyncio.sleep(1)


async def setup(base: str, n: int, admin_email: str, admin_password: str) -> tuple[str, list[tuple[str, int]]]:
    async with httpx.AsyncClient(base_url=base, timeout=120) as c:
        people = [
            {
                "employee_id": f"LT-{i:03d}",
                "name": f"Load Test {i:03d}",
                "department": random.choice(["Eng", "Sales", "Ops"]),
                "manager_id": "LT-MGR",
            }
            for i in range(n)
        ] + [{"employee_id": "LT-MGR", "name": "LT Manager"}]
        (await c.post("/api/dev/crm/employees", json=people)).raise_for_status()
        start = now() - timedelta(hours=2)
        for i in range(n):  # everyone punched in 2 h ago
            (
                await c.post(
                    "/api/dev/crm/events", json={"employee_id": f"LT-{i:03d}", "event": "punch_in", "at": start.isoformat()}
                )
            ).raise_for_status()
        tok = (await c.post("/api/admin/auth/login", json={"email": admin_email, "password": admin_password})).json()[
            "access_token"
        ]
        adm = {"Authorization": f"Bearer {tok}"}
        tokens = [
            (await c.post("/api/admin/enroll-tokens", headers=adm, json={"crm_employee_id": f"LT-{i:03d}"})).json()[
                "enroll_token"
            ]
            for i in range(n)
        ]

        # registration burst: all laptops enroll at the same moment (e.g. after a mass install)
        async def reg(i: int):
            r = await timed(
                "register (burst)", c.post("/api/agent/register", json={"enroll_token": tokens[i], "hostname": f"LT-PC-{i:03d}"})
            )
            return r.json() if r is not None and r.status_code == 200 else None

        t = time.perf_counter()
        regs = await asyncio.gather(*(reg(i) for i in range(n)))
        print(f"registration burst: {sum(r is not None for r in regs)}/{n} ok in {time.perf_counter() - t:.1f}s")
        return tok, [(r["device_token"], r["device_id"]) for r in regs if r]


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def report(duration: float) -> str:
    lines = [f"{'endpoint':24} {'calls':>7} {'req/s':>7} {'p50 ms':>8} {'p95 ms':>8} {'p99 ms':>8} {'max ms':>8} {'errors':>7}"]
    for name in sorted(STATS):
        v = STATS[name]
        lines.append(
            f"{name:24} {len(v):7d} {len(v) / duration:7.1f} {statistics.median(v):8.0f} {pct(v, 95):8.0f} "
            f"{pct(v, 99):8.0f} {max(v):8.0f} {len(ERRORS.get(name, [])):7d}"
        )
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8765")
    ap.add_argument("--agents", type=int, default=200)
    ap.add_argument("--duration", type=int, default=180, help="seconds of steady load")
    ap.add_argument("--speedup", type=float, default=8, help="how much faster than production intervals")
    ap.add_argument("--admin-email", required=True)
    ap.add_argument("--admin-password", required=True)
    ap.add_argument("--config-path", help="server's monitoring.yaml, to measure config push fan-out")
    a = ap.parse_args()

    print(f"setting up {a.agents} laptops ...")
    admin_token, devices = await setup(a.base_url, a.agents, a.admin_email, a.admin_password)
    shots = [make_jpeg(i) for i in range(8)]
    size_kb = sum(map(len, shots)) // len(shots) // 1024
    print(f"screenshot size ~{size_kb} KB; steady load for {a.duration}s at {a.speedup}x production rate")

    limits = httpx.Limits(max_connections=a.agents + 20, max_keepalive_connections=a.agents + 20)
    async with httpx.AsyncClient(base_url=a.base_url, timeout=60, limits=limits) as client:
        until = time.time() + a.duration
        agents = [Agent(i, a.base_url, tok, dev, client, a.speedup, shots) for i, (tok, dev) in enumerate(devices)]

        async def config_push() -> None:
            if not a.config_path:
                return
            await asyncio.sleep(a.duration / 2)
            p = Path(a.config_path)
            text = await asyncio.to_thread(p.read_text, encoding="utf-8")
            t0 = time.time()
            await asyncio.to_thread(
                p.write_text, text.replace("idle_threshold_min: 5", "idle_threshold_min: 6"), encoding="utf-8"
            )
            await asyncio.sleep(20)
            got = [v - t0 for v in CONFIG_SEEN.values()]
            print(
                f"config push: {len(got)}/{len(agents)} laptops got config.updated; "
                f"p50 {pct(got, 50):.1f}s, max {max(got) if got else 0:.1f}s after the file was saved"
            )
            await asyncio.to_thread(p.write_text, text, encoding="utf-8")

        async def ws_monitor() -> None:
            peak = 0
            while time.time() < until:
                peak = max(peak, WS["connected"])
                await asyncio.sleep(1)
            print(f"websockets: peak {peak} open at once, {WS['drops']} connection failures, {WS['messages']} messages received")

        t0 = time.time()
        await asyncio.gather(
            *(ag.run(until) for ag in agents),
            dashboard_users(a.base_url, admin_token, until),
            crm_traffic(a.base_url, until, a.agents),
            config_push(),
            ws_monitor(),
        )
        elapsed = time.time() - t0

    print()
    print(report(elapsed))
    total = sum(len(v) for v in STATS.values())
    errs = sum(len(v) for k, v in ERRORS.items() if k != "ws")
    print(f"\ntotal HTTP calls: {total}, errors: {errs} ({errs / max(1, total) * 100:.2f}%)")
    for name, errs_ in ERRORS.items():
        if errs_:
            print(f"  {name}: {len(errs_)} e.g. {errs_[0]}")


if __name__ == "__main__":
    asyncio.run(main())
