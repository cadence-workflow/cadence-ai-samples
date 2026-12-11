"""Submit the same greeting prompt as the other Concept 01 variants."""

import asyncio
from datetime import timedelta
from uuid import uuid4

from cadence import Client

from workflow import DOMAIN, TARGET, TASK_LIST, WORKFLOW

PROMPT = "Say hello in one short sentence."


async def main() -> None:
    async with Client(target=TARGET, domain=DOMAIN) as client:
        execution = await client.start_workflow(
            WORKFLOW,
            PROMPT,
            task_list=TASK_LIST,
            workflow_id=f"concept-01-c-agentsubstrate-{uuid4().hex[:8]}",
            execution_start_to_close_timeout=timedelta(minutes=5),
            task_start_to_close_timeout=timedelta(seconds=30),
        )
    print(f"workflow_id={execution.workflow_id}")
    print(f"run_id={execution.run_id}")


if __name__ == "__main__":
    asyncio.run(main())
