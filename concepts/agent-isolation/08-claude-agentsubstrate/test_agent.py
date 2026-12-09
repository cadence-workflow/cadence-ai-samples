import asyncio
import json
import os
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from cadence import Client
from cadence.api.v1.service_workflow_pb2 import GetWorkflowExecutionHistoryRequest
from cadence.worker import Worker

from brain import APPROVAL_SIGNAL, WORKFLOW, registry
from sandbox.fixture import ORIGINAL, READ, REPLACE, UPDATED, run_tool
from hands import SPACE, _ate, model_turn
from main import DOMAIN, PROMPT, TARGET, TASK_LIST, pending_approval, result


def test_fixture_write_is_repeatable_and_checks_original(tmp_path):
    path = tmp_path / "greeting.txt"
    assert run_tool(path, READ, {})["content"] == ORIGINAL
    change = {"expected": ORIGINAL, "replacement": UPDATED}
    assert run_tool(path, REPLACE, change) == run_tool(path, REPLACE, change)
    assert run_tool(path, REPLACE, {**change, "replacement": "Other"})["is_error"]
    assert path.read_text() == UPDATED


@pytest.mark.parametrize(
    ("name", "arg"),
    [
        ("bash", {"command": "echo x"}),
        (READ, {"path": "/tmp/other.txt"}),
        (REPLACE, {"expected": ORIGINAL, "replacement": "two\nlines"}),
        (REPLACE, {"expected": ORIGINAL, "replacement": "x" * 121}),
        (REPLACE, ["not", "an", "object"]),
    ],
)
def test_tools_cannot_select_other_operations_or_paths(tmp_path, name, arg):
    path = tmp_path / "greeting.txt"
    assert run_tool(path, name, arg)["is_error"]
    assert not path.exists()


def test_claude_message_adapter_without_network(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    client_class = anthropic.AsyncAnthropic
    messages = [{"role": "user", "content": PROMPT}]
    blocks = [
        {"type": "text", "text": "I'll read the greeting."},
        {"type": "tool_use", "id": "toolu_fixture", "name": READ, "input": {}},
    ]

    def respond(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/messages"
        assert body["messages"] == messages
        assert [tool["name"] for tool in body["tools"]] == [READ, REPLACE]
        return httpx.Response(200, json={
            "id": "msg_fixture",
            "type": "message",
            "role": "assistant",
            "model": "claude-test",
            "stop_reason": "tool_use",
            "content": blocks,
            "usage": {"input_tokens": 10, "output_tokens": 10},
        })

    def mock_client(**options):
        return client_class(
            base_url="https://unused.invalid",
            api_key="fixture-key",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
            **options,
        )

    monkeypatch.setenv("CADENCE_DEMO_ENABLE_CLAUDE", "1")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", mock_client)
    assert asyncio.run(model_turn({"model": "claude-test", "messages": messages})) == {
        "stop_reason": "tool_use",
        "content": blocks,
    }


async def start(client, *, substrate=False, max_turns=6):
    actor = f"cadence-agent-{uuid4().hex[:12]}"
    return await client.start_workflow(
        WORKFLOW,
        {
            "actor": actor,
            "model": None,
            "substrate": substrate,
            "max_turns": max_turns,
            "prompt": PROMPT,
        },
        task_list=TASK_LIST,
        workflow_id=actor,
        execution_start_to_close_timeout=timedelta(minutes=10),
    )


async def pending(client, execution):
    while True:
        value = await pending_approval(client, execution.workflow_id)
        if value:
            return value
        await asyncio.sleep(0.15)


async def signal(client, execution, approval_id, approved):
    await client.signal_workflow(
        execution.workflow_id, "", APPROVAL_SIGNAL, {"approval_id": approval_id, "approved": approved}
    )


async def history(client, execution):
    response = await client.workflow_stub.GetWorkflowExecutionHistory(
        GetWorkflowExecutionHistoryRequest(
            domain=client.domain, workflow_execution=execution, skip_archival=True
        )
    )
    return response.history.events


async def verify(substrate: bool, approve: bool, max_turns: int = 6):
    async with asyncio.timeout(240), Client(domain=DOMAIN, target=TARGET) as client:
        async with Worker(client, TASK_LIST, registry):
            execution = await start(client, substrate=substrate, max_turns=max_turns)
            approval = await pending(client, execution)
            assert approval["input"] == {"expected": ORIGINAL, "replacement": UPDATED}
            if substrate:
                status = await _ate("get", "actor", execution.workflow_id, "-a", SPACE)
                out, err = await status.communicate()
                assert status.returncode == 0, err.decode()
                assert b"ACTOR_STATE_SUSPENDED" in out
            await signal(client, execution, "another-tool-call", not approve)

        # A fresh Worker must reconstruct the pending tool from history.
        async with Worker(client, TASK_LIST, registry):
            assert await pending(client, execution) == approval
            await signal(client, execution, approval["approval_id"], approve)
            actual = await result(client, execution.workflow_id, execution.run_id)
        if max_turns == 3:
            assert actual == "Reached the total limit of 3 model turns."
        else:
            assert actual == f"Final greeting: {UPDATED if approve else ORIGINAL}"
        old_history = await history(client, execution)
        rollover = old_history[-1].workflow_execution_continued_as_new_event_attributes
        assert rollover.new_execution_run_id
        new_execution = type(execution)(
            workflow_id=execution.workflow_id, run_id=rollover.new_execution_run_id
        )
        new_history = await history(client, new_execution)
        old_activities, new_activities = (
            [
                event.activity_task_scheduled_event_attributes.activity_type.name
                for event in events
                if event.HasField("activity_task_scheduled_event_attributes")
            ]
            for events in [old_history, new_history]
        )
        assert old_activities.count("model_turn") + new_activities.count("model_turn") == (
            3 if max_turns == 3 else 4
        )
        assert old_activities.count("execute_tool") == (2 if approve else 1)
        assert "create_fixture" not in new_activities and "delete_fixture" not in old_activities
        assert "delete_fixture" in new_activities
        if substrate:
            status = await _ate("get", "actor", execution.workflow_id, "-a", SPACE)
            _, err = await status.communicate()
            assert status.returncode and b"NotFound" in err


@pytest.mark.skipif(not os.environ.get("TEST_CADENCE"), reason="requires local Cadence")
@pytest.mark.parametrize(("approve", "max_turns"), [(True, 6), (False, 6), (False, 3)])
def test_cadence_replay_and_continue_as_new(approve, max_turns):
    asyncio.run(verify(False, approve, max_turns))


@pytest.mark.skipif(not os.environ.get("TEST_SUBSTRATE"), reason="requires local Substrate")
def test_substrate_suspends_and_resumes_actor():
    asyncio.run(verify(True, True))
