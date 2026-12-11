"""Host Activity that creates, calls, and deletes one Substrate actor."""

import asyncio
import json
import logging
import os
import re
from collections import deque
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from uuid import uuid4

from cadence import activity

logger = logging.getLogger(__name__)

RUN_SUBSTRATE_AGENT_ACTIVITY = "concept.run_substrate_agent"
SPACE = "cadence-concept-01-c"
TEMPLATE = "greeting-agent"
EGRESS_POLICY = Path(__file__).with_name("sandbox") / "egress-policy.yaml"
GREETING_TIMEOUT_SECONDS = 70
MAX_GREETING_BYTES = 8192


async def _ate(*args: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        os.environ.get("KUBECTL_ATE", "kubectl-ate"),
        "--context", os.environ.get("ATE_CONTEXT", "kind-kind"),
        *args, "-a", SPACE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.communicate()


async def _run_ate(*args: str, ignore_not_found: bool = False) -> None:
    process = await _ate(*args)
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    finally:
        await _stop(process)
    if process.returncode and not (ignore_not_found and b"code = NotFound " in stderr):
        detail = stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Substrate {' '.join(args[:3])} failed: {detail}")


async def _proxy_port(stderr: asyncio.StreamReader) -> int:
    recent = deque(maxlen=12)
    reason = "exited"
    try:
        async with asyncio.timeout(20):
            while line := await stderr.readline():
                match = re.match(rb"Proxying 127\.0\.0\.1:(\d+) -> ", line)
                if match:
                    return int(match[1])
                recent.append(line[-1024:])
    except TimeoutError:
        reason = "timed out"
    detail = b"".join(recent).decode(errors="replace").strip() or "no stderr output"
    raise RuntimeError(f"Substrate actor proxy {reason} before opening a listener: {detail}")


def _request_greeting(port: int, prompt: str) -> str:
    # Connect directly to loopback; HTTPConnection does not follow redirects
    # or decode compressed response bodies.
    with closing(HTTPConnection("127.0.0.1", port, timeout=GREETING_TIMEOUT_SECONDS)) as client:
        client.request(
            "POST",
            "/greeting",
            body=json.dumps({"prompt": prompt}).encode(),
            headers={"Content-Type": "application/json", "Accept-Encoding": "identity"},
        )
        with client.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"Substrate agent returned HTTP {response.status}.")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise RuntimeError("Substrate agent returned an unsupported content encoding.")
            body = response.read(MAX_GREETING_BYTES + 1)

    if len(body) > MAX_GREETING_BYTES:
        raise RuntimeError("Substrate agent response exceeded the size limit.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise RuntimeError("Substrate agent returned invalid JSON.") from exc
    greeting = data.get("greeting") if isinstance(data, dict) else None
    if not isinstance(greeting, str) or not greeting.strip():
        raise RuntimeError("Substrate agent returned an empty greeting.")
    return greeting.strip()


async def _call_actor(actor: str, prompt: str) -> str:
    # Port 0 asks the CLI to bind an available loopback port.
    proxy = await _ate("proxy", "actor", actor, "0:8080", "--address", "127.0.0.1")
    try:
        assert proxy.stderr is not None
        port = await _proxy_port(proxy.stderr)
        async with asyncio.timeout(GREETING_TIMEOUT_SECONDS):
            return await asyncio.to_thread(_request_greeting, port, prompt)
    finally:
        await _stop(proxy)


@activity.defn(name=RUN_SUBSTRATE_AGENT_ACTIVITY)
async def run_substrate_agent(prompt: str) -> str:
    # Never recycle actor names: Substrate caches egress policy by actor name.
    actor = f"greeting-{uuid4().hex}"
    logger.info("Creating Substrate actor %s in %s", actor, SPACE)
    try:
        await _run_ate("create", "actor", actor, "--template", TEMPLATE)
        await _run_ate("create", "egress-policy", actor, "-f", str(EGRESS_POLICY))
        return await _call_actor(actor, prompt)
    finally:
        # Try even if creation failed: the server may have applied the request
        # before the CLI timed out or lost its connection.
        try:
            await _run_ate("delete", "actor", actor, ignore_not_found=True)
        except Exception:
            logger.exception("Could not delete Substrate actor %s in %s", actor, SPACE)
