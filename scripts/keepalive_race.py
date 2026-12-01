"""
THE KEEP-ALIVE RACE (Phase 8), reproduced:

    python -m scripts.keepalive_race --base-url http://api:8004

Found by the load test: 1-2 pushes per run lost their connection while the
server logged NO error. 200 connections each make a request, stay idle for
4.99-5.01 s, then send again on the SAME connection. Uvicorn closes idle
connections after --timeout-keep-alive (5 s by default); a request sent just
as the server closes gets no answer (ReadError / RemoteProtocolError).

Measured (Phase 8): Uvicorn's default 5 s -> 8 of 200 failed.
With --timeout-keep-alive 75 (the Dockerfile now) -> 0 of 200.
The idle timeout must be LONGER on the server than on any client or load
balancer in front of it (OkHttp keeps idle connections 5 minutes).
"""

import argparse
import asyncio
import random

import httpx


async def one(base_url: str, rng: random.Random) -> str:
    # keepalive_expiry=30: the CLIENT keeps the connection longer than the server (like OkHttp: 5 minutes)
    async with httpx.AsyncClient(base_url=base_url, limits=httpx.Limits(keepalive_expiry=30)) as http:
        await http.get("/health")
        await asyncio.sleep(rng.uniform(4.99, 5.01))
        try:
            await http.get("/health")
            return "ok"
        except httpx.TransportError as error:
            return type(error).__name__


async def main(base_url: str) -> None:
    rng = random.Random(1)
    outcomes = await asyncio.gather(*(one(base_url, rng) for _ in range(200)))
    print({name: outcomes.count(name) for name in sorted(set(outcomes))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8004")
    asyncio.run(main(parser.parse_args().base_url))
