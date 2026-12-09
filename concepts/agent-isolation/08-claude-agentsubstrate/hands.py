"""Cadence Activities for a model turn and an isolated fixture."""

import asyncio
import os
import re
from pathlib import Path

import httpx
from cadence import activity

from sandbox.fixture import READ, REPLACE, UPDATED, run_tool, valid_tool

SPACE = "cadence-agent-demo"
TEMPLATE = "greeting-fixture"
TOOL_SCHEMAS = [
    {
        "name": READ,
        "description": "Read greeting.txt in the isolated demo fixture.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": REPLACE,
        "description": "Replace the exact single line of greeting.txt, with human approval.",
        "input_schema": {
            "type": "object",
            "properties": {key: {"type": "string"} for key in ("expected", "replacement")},
            "required": ["expected", "replacement"],
            "additionalProperties": False,
        },
    },
]


def scripted_turn(turn: int, messages: list[dict]) -> dict:
    last_result = messages[-1]["content"] if turn else []
    if turn in (0, 2):
        name, args = READ, {}
    elif turn == 1 and not last_result[0].get("is_error"):
        name = REPLACE
        args = {"expected": last_result[0]["content"], "replacement": UPDATED}
    else:
        result = last_result[0]
        text = f"Tool failed: {result['content']}" if result.get("is_error") else (
            f"Final greeting: {result['content']}"
        )
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}
    return {
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": f"toolu_demo_{turn}", "name": name, "input": args}],
    }


@activity.defn
async def model_turn(inp: dict) -> dict:
    if inp["model"] is None:
        return scripted_turn(inp["turn"], inp["messages"])

    if os.environ.get("CADENCE_DEMO_ENABLE_CLAUDE") != "1":
        raise RuntimeError("The Worker must opt in to live Claude inference.")
    from anthropic import AsyncAnthropic

    # Keep provider I/O and credentials entirely on the Worker.
    async with AsyncAnthropic(timeout=45, max_retries=0) as client:
        response = await client.messages.create(
            model=inp["model"],
            max_tokens=512,
            messages=inp["messages"],
            tools=TOOL_SCHEMAS,
        )
    content = []
    for block in response.content:
        if block.type == "text":
            content.append({"type": "text", "text": block.text})
        elif block.type == "tool_use":
            content.append(
                {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
            )
        else:
            raise RuntimeError(f"Unsupported Claude content block: {block.type}")
    return {"stop_reason": response.stop_reason, "content": content}


def _actor(inp: dict) -> str:
    actor = inp["actor"]
    if not re.fullmatch(r"cadence-agent-[0-9a-f]{12}", actor):
        raise ValueError("Invalid demo actor name.")
    return actor


def _local_path(actor: str) -> Path:
    return Path(__file__).parent / ".tmp" / "scripted" / actor / "greeting.txt"


async def _ate(*args: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        os.environ.get("KUBECTL_ATE", "kubectl-ate"),
        "--context", os.environ.get("ATE_CONTEXT", "kind-kind"),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.communicate()


async def _lifecycle(verb: str, actor: str, *args: str, ignore: str = "") -> None:
    process = await _ate(verb, "actor", actor, "-a", SPACE, *args)
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=75)
    finally:
        await _stop(process)
    if process.returncode:
        error = stderr.decode(errors="replace").strip()
        if not ignore or f"code = {ignore} " not in error:
            raise RuntimeError(f"Substrate {verb} failed: {error[-1200:]}")


@activity.defn
async def create_fixture(inp: dict) -> str:
    actor = _actor(inp)
    if inp["substrate"]:
        await _lifecycle("create", actor, "--template", TEMPLATE, ignore="AlreadyExists")
    else:
        _local_path(actor).parent.mkdir(parents=True, exist_ok=True)
    return actor


@activity.defn
async def suspend_fixture(inp: dict) -> None:
    actor = _actor(inp)
    if inp["substrate"]:
        await _lifecycle("suspend", actor, "--mode", "sync")


@activity.defn
async def delete_fixture(inp: dict) -> None:
    actor = _actor(inp)
    if inp["substrate"]:
        await _lifecycle("delete", actor, ignore="NotFound")
    else:
        path = _local_path(actor)
        path.unlink(missing_ok=True)
        if path.parent.exists():
            path.parent.rmdir()


async def _substrate_tool(actor: str, name: str, args: dict) -> dict:
    # The proxy binds to a fresh loopback port and resumes the actor on connection.
    process = await _ate("proxy", "actor", actor, "0:8080", "-a", SPACE, "--address", "127.0.0.1")
    try:
        async with asyncio.timeout(25):
            while line := await process.stderr.readline():
                match = re.match(rb"Proxying 127\.0\.0\.1:(\d+) -> ", line)
                if match:
                    port = int(match[1])
                    break
            else:
                raise RuntimeError("Substrate actor proxy exited before opening a listener.")
        async with httpx.AsyncClient(trust_env=False, timeout=40) as client:
            url = f"http://127.0.0.1:{port}/greeting"
            response = await (client.get(url) if name == READ else client.put(url, json=args))
            response.raise_for_status()
            return response.json()
    finally:
        await _stop(process)


@activity.defn
async def execute_tool(inp: dict) -> dict:
    actor = _actor(inp)
    name, args = inp["name"], inp["input"]
    if not valid_tool(name, args):
        return {"content": "Invalid fixture tool or arguments.", "is_error": True}
    if inp["substrate"]:
        return await _substrate_tool(actor, name, args)
    return run_tool(_local_path(actor), name, args)
