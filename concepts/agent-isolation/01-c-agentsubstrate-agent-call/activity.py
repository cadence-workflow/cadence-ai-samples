"""Host Activity that creates, calls, and deletes one Substrate actor."""

import asyncio
import logging
import os
import re
from pathlib import Path
from uuid import uuid4

import httpx
from cadence import activity

logger = logging.getLogger(__name__)

RUN_SUBSTRATE_AGENT_ACTIVITY = "concept.run_substrate_agent"
SPACE = "cadence-concept-01-c"
TEMPLATE = "greeting-agent"
EGRESS_POLICY = Path(__file__).with_name("sandbox") / "egress-policy.yaml"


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


async def _call_actor(actor: str, prompt: str) -> str:
    # Port 0 asks the CLI to bind an available loopback port.
    proxy = await _ate("proxy", "actor", actor, "0:8080", "--address", "127.0.0.1")
    try:
        async with asyncio.timeout(20):
            while line := await proxy.stderr.readline():
                match = re.match(rb"Proxying 127\.0\.0\.1:(\d+) -> ", line)
                if match:
                    port = int(match[1])
                    break
            else:
                raise RuntimeError("Substrate actor proxy exited before opening a listener.")

        async with httpx.AsyncClient(trust_env=False, timeout=70) as client:
            response = await client.post(f"http://127.0.0.1:{port}/greeting", json={"prompt": prompt})
            response.raise_for_status()
            greeting = response.json().get("greeting")
        if not isinstance(greeting, str) or not greeting.strip():
            raise RuntimeError("Substrate agent returned an empty greeting.")
        return greeting.strip()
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
