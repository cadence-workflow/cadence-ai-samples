"""Poll local Cadence for Concept 01-c work."""

import asyncio
import logging

from cadence import Client
from cadence.worker import Worker

from workflow import DOMAIN, TARGET, TASK_LIST, registry


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    async with Client(target=TARGET, domain=DOMAIN) as client:
        async with Worker(client, TASK_LIST, registry):
            print(f"Worker polling domain={DOMAIN} task_list={TASK_LIST}", flush=True)
            await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Worker stopped")
