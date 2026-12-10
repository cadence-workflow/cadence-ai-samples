import unittest
from unittest.mock import AsyncMock, call, patch

from activity import EGRESS_POLICY, TEMPLATE, run_substrate_agent


class SubstrateActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_configures_actor_before_call_and_deletes_it(self):
        with patch("activity._run_ate") as ate, patch(
            "activity._call_actor", return_value="Hello!"
        ) as greet:
            order = AsyncMock()
            order.attach_mock(ate, "ate")
            order.attach_mock(greet, "greet")
            self.assertEqual(await run_substrate_agent("Say hello."), "Hello!")
        actor = ate.await_args_list[0].args[2]
        self.assertRegex(actor, r"^greeting-[0-9a-f]{32}$")
        self.assertEqual(
            order.mock_calls,
            [
                call.ate("create", "actor", actor, "--template", TEMPLATE),
                call.ate("create", "egress-policy", actor, "-f", str(EGRESS_POLICY)),
                call.greet(actor, "Say hello."),
                call.ate("delete", "actor", actor, ignore_not_found=True),
            ],
        )

    async def test_deletes_actor_when_model_call_fails(self):
        with patch("activity._run_ate") as ate, patch(
            "activity._call_actor", side_effect=RuntimeError("Model failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "Model failed"):
                await run_substrate_agent("Say hello.")
        actor = ate.await_args_list[0].args[2]
        ate.assert_awaited_with("delete", "actor", actor, ignore_not_found=True)

    async def test_attempts_cleanup_when_creation_outcome_is_unknown(self):
        with patch("activity._run_ate", side_effect=[TimeoutError(), None]) as ate, patch(
            "activity._call_actor"
        ) as greet:
            with self.assertRaises(TimeoutError):
                await run_substrate_agent("Say hello.")
        actor = ate.await_args_list[0].args[2]
        ate.assert_awaited_with("delete", "actor", actor, ignore_not_found=True)
        greet.assert_not_awaited()
