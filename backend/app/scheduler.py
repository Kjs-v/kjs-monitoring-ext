"""Scheduler process: `python -m app.scheduler` (one instance only)."""

import asyncio
import logging

from app.core.runtime_config import get_runtime_config
from app.core.settings import get_settings
from app.jobs import start_jobs
from app.services.realtime import hub


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = get_settings()
    s.check_production_secrets()
    rc = get_runtime_config()
    await hub.start(s.redis_url, listen=False)  # publish only; API workers deliver
    tasks = start_jobs()
    tasks.append(asyncio.create_task(rc.watch(s.config_watch_seconds)))
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
