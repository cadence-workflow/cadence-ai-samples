"""Cadence owns the durable loop. Only Activities touch the model or fixture."""

from datetime import timedelta

from cadence import Registry, workflow
from cadence.error import ActivityFailure

from sandbox.fixture import REPLACE, valid_tool
from hands import create_fixture, delete_fixture, execute_tool, model_turn, suspend_fixture

WORKFLOW = "DurableGreetingAgent"
APPROVAL_SIGNAL = "tool-approval"
PENDING_QUERY = "pending-approval"
TURNS_PER_RUN = 2
MAX_TURNS = 8
registry = Registry()

for handler in (create_fixture, delete_fixture, execute_tool, model_turn, suspend_fixture):
    registry.register_activity(handler)


async def call(name: str, result_type: type, inp: dict, *, attempts: int = 3):
    return await workflow.execute_activity(
        name,
        result_type,
        inp,
        start_to_close_timeout=timedelta(seconds=85),
        schedule_to_close_timeout=timedelta(minutes=5),
        retry_policy={
            "initial_interval": timedelta(seconds=2),
            "backoff_coefficient": 2.0,
            "maximum_attempts": attempts,
        },
    )


@registry.workflow()
class DurableGreetingAgent:
    def __init__(self) -> None:
        self.pending: dict = {}
        self.decision: bool | None = None

    @workflow.query(name=PENDING_QUERY)
    def pending_approval(self) -> dict:
        return self.pending

    @workflow.signal(name=APPROVAL_SIGNAL)
    def approve(self, decision: dict) -> None:
        if (
            self.pending
            and decision.get("approval_id") == self.pending["approval_id"]
            and type(decision.get("approved")) is bool
            and self.decision is None
        ):
            self.decision = decision["approved"]

    async def tool_result(self, env: dict, tool: dict, approval_id: str) -> dict:
        name, args = tool["name"], tool["input"]
        if not valid_tool(name, args):
            outcome = {"content": "Invalid fixture tool or arguments.", "is_error": True}
        else:
            if name == REPLACE:
                await call("suspend_fixture", type(None), env)
                self.pending = {"approval_id": approval_id, "tool": name, "input": args}
                await workflow.wait_condition(lambda: self.decision is not None)
                approved = self.decision
                self.pending, self.decision = {}, None
                if not approved:
                    return {
                        "type": "tool_result", "tool_use_id": tool["id"],
                        "content": "Change denied by reviewer.", "is_error": True,
                    }
            outcome = await call("execute_tool", dict, {**env, "name": name, "input": args})
        return {"type": "tool_result", "tool_use_id": tool["id"], **outcome}

    async def turns(self, req: dict, env: dict) -> str | dict:
        limit = req["max_turns"]
        offset = req.get("turn_offset", 0)
        messages = req.get("messages") or [{"role": "user", "content": req["prompt"]}]

        for turn in range(offset, min(offset + TURNS_PER_RUN, limit)):
            response = await call(
                "model_turn", dict,
                {"model": req["model"], "turn": turn, "messages": messages},
                attempts=1,  # A lost provider reply can still incur an inference charge.
            )
            blocks = response["content"]
            if response["stop_reason"] == "end_turn":
                return "\n".join(b["text"] for b in blocks if b["type"] == "text")
            tools = [b for b in blocks if b["type"] == "tool_use"]
            if response["stop_reason"] != "tool_use" or not 1 <= len(tools) <= 4:
                return f"Model stopped without a complete turn ({response['stop_reason']})."
            if turn + 1 == limit:
                return f"Reached the total limit of {limit} model turns."

            results = []
            for index, tool in enumerate(tools):
                approval_id = f"{turn + 1}:{index + 1}:{tool['id']}"
                results.append(await self.tool_result(env, tool, approval_id))
            messages = [
                *messages,
                {"role": "assistant", "content": blocks},
                {"role": "user", "content": results},
            ]

        return {**req, "messages": messages, "turn_offset": offset + TURNS_PER_RUN}

    @workflow.run
    async def run(self, req: dict) -> str:
        limit = req["max_turns"]
        if type(limit) is not int or not 1 <= limit <= MAX_TURNS:
            return f"max_turns must be between 1 and {MAX_TURNS}."
        env = {"actor": req["actor"], "substrate": req["substrate"]}
        try:
            if not req.get("turn_offset"):
                await call("create_fixture", str, env)
            outcome = await self.turns(req, env)
        except Exception:
            try:
                await call("delete_fixture", type(None), env)
            except ActivityFailure:
                pass  # Preserve the original failure; cleanup has its own history event.
            raise

        if isinstance(outcome, dict):
            workflow.continue_as_new(outcome)
        await call("delete_fixture", type(None), env)
        return outcome
