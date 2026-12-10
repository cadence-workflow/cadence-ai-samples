"""Greeting Workflow that runs the entire sandboxed agent in one Activity."""

from datetime import timedelta

from cadence import workflow
from cadence.worker import Registry

from activity import RUN_SUBSTRATE_AGENT_ACTIVITY, run_substrate_agent

WORKFLOW = "SubstrateGreetingWorkflow"
TASK_LIST = "concept-01-c-agentsubstrate"
TARGET = "localhost:7833"
DOMAIN = "default"
registry = Registry()
registry.register_activity(run_substrate_agent)


@registry.workflow()
class SubstrateGreetingWorkflow:
    @workflow.run
    async def run(self, prompt: str) -> str:
        return await workflow.execute_activity(
            RUN_SUBSTRATE_AGENT_ACTIVITY,
            str,
            prompt,
            schedule_to_close_timeout=timedelta(minutes=4),
            start_to_close_timeout=timedelta(minutes=4),
        )
