"""Worker and operator commands for the durable greeting sample."""

import argparse
import asyncio
import json
import logging
from datetime import timedelta
from uuid import uuid4

from cadence import Client
from cadence.api.v1.common_pb2 import WorkflowExecution
from cadence.api.v1.history_pb2 import EventFilterType
from cadence.api.v1.service_workflow_pb2 import GetWorkflowExecutionHistoryRequest
from cadence.error import CadenceRpcError
from cadence.worker import Worker

from brain import APPROVAL_SIGNAL, MAX_TURNS, PENDING_QUERY, WORKFLOW, registry

TARGET = "localhost:7833"
DOMAIN = "default"
TASK_LIST = "concept-08-durable-agent"
PROMPT = (
    "Read greeting.txt, propose replacing its current single line with 'Hello, Cadence!', "
    "then read it back and report the actual greeting. If approval is denied, "
    "read back the current greeting without trying another edit."
)


async def result(client: Client, workflow_id: str, run_id: str) -> str:
    """Follow Continue-As-New to the final close event."""
    while True:
        history = await client.workflow_stub.GetWorkflowExecutionHistory(
            GetWorkflowExecutionHistoryRequest(
                domain=client.domain,
                workflow_execution=WorkflowExecution(workflow_id=workflow_id, run_id=run_id),
                history_event_filter_type=EventFilterType.EVENT_FILTER_TYPE_CLOSE_EVENT,
                wait_for_new_event=True,
                skip_archival=True,
            )
        )
        if not history.history.events:
            continue
        event = history.history.events[-1]
        if event.HasField("workflow_execution_continued_as_new_event_attributes"):
            run_id = event.workflow_execution_continued_as_new_event_attributes.new_execution_run_id
        elif event.HasField("workflow_execution_completed_event_attributes"):
            payload = event.workflow_execution_completed_event_attributes.result
            return client.data_converter.from_data(payload, [str])[0]
        else:
            raise RuntimeError(f"Workflow did not complete successfully: {event}")


async def pending_approval(client: Client, workflow_id: str) -> dict:
    try:
        return await client.query_workflow(workflow_id, "", PENDING_QUERY, result_type=dict)
    except CadenceRpcError as exc:
        if exc.args[:1] == (
            "workflow must handle at least one decision task before it can be queried",
        ):
            return {}
        raise


async def main(args: argparse.Namespace) -> None:
    async with Client(target=TARGET, domain=DOMAIN) as client:
        if args.command == "worker":
            logging.basicConfig(level=logging.INFO, format="%(message)s")
            async with Worker(client, TASK_LIST, registry):
                print(f"Polling {DOMAIN}/{TASK_LIST}", flush=True)
                await asyncio.Event().wait()
        elif args.command == "start":
            actor = f"cadence-agent-{uuid4().hex[:12]}"
            execution = await client.start_workflow(
                WORKFLOW,
                {
                    "actor": actor,
                    "model": args.model,
                    "substrate": args.substrate,
                    "max_turns": args.max_turns,
                    "prompt": PROMPT,
                },
                task_list=TASK_LIST,
                workflow_id=actor,
                execution_start_to_close_timeout=timedelta(minutes=30),
                task_start_to_close_timeout=timedelta(seconds=30),
            )
            print(f"workflow_id={execution.workflow_id}\nrun_id={execution.run_id}")
        elif args.command == "pending":
            print(json.dumps(await pending_approval(client, args.workflow_id), indent=2))
        elif args.command == "decide":
            await client.signal_workflow(
                args.workflow_id,
                "",
                APPROVAL_SIGNAL,
                {"approval_id": args.approval_id, "approved": args.decision == "approve"},
            )
            print("Decision signal sent.")
        elif args.command == "result":
            print(await result(client, args.workflow_id, args.run_id))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("worker", help="Poll for agent work")
    start = commands.add_parser("start", help="Start a scripted or live agent")
    start.add_argument("--substrate", action="store_true", help="Use a real Substrate sandbox")
    start.add_argument("--model", help="Use a live Claude model ID instead of scripted turns")
    start.add_argument("--max-turns", type=int, choices=range(1, MAX_TURNS + 1), default=6)
    pending = commands.add_parser("pending", help="Show the exact change awaiting approval")
    pending.add_argument("workflow_id")
    decide = commands.add_parser("decide", help="Send a decision for a pending approval ID")
    decide.add_argument("workflow_id")
    decide.add_argument("approval_id")
    decide.add_argument("decision", choices=("approve", "deny"))
    show = commands.add_parser("result", help="Watch for the final workflow result")
    show.add_argument("workflow_id")
    show.add_argument("--run-id", default="")
    return parser.parse_args()


if __name__ == "__main__":
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        pass
