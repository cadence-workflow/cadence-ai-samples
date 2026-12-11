import asyncio
import json
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import AsyncMock, call, patch

from activity import (
    EGRESS_POLICY,
    MAX_GREETING_BYTES,
    TEMPLATE,
    _proxy_port,
    _request_greeting,
    run_substrate_agent,
)


class ProxyStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_loopback_port_after_warnings(self):
        stderr = asyncio.StreamReader()
        stderr.feed_data(b"Warning: using default credentials\nProxying 127.0.0.1:48231 -> actor:8080\n")
        self.assertEqual(await _proxy_port(stderr), 48231)

    async def test_preserves_stderr_when_proxy_exits(self):
        stderr = asyncio.StreamReader()
        stderr.feed_data(b"Warning: using default credentials\nError: permission denied\n")
        stderr.feed_eof()
        with self.assertRaisesRegex(RuntimeError, r"(?s)exited.*Warning:.*permission denied"):
            await _proxy_port(stderr)

    async def test_preserves_stderr_when_proxy_times_out(self):
        stderr = asyncio.StreamReader()
        stderr.feed_data(b"Connecting to the router\n")
        with patch("activity.asyncio.timeout", return_value=asyncio.timeout(0)):
            with self.assertRaisesRegex(RuntimeError, "timed out.*Connecting to the router"):
                await _proxy_port(stderr)


class GreetingResponseTests(unittest.TestCase):
    def request(self, status, body, headers=None):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                prompt = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers["Accept-Encoding"], prompt))
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.timeout = 2
            thread = Thread(target=server.handle_request)
            thread.start()
            try:
                return _request_greeting(server.server_port, "Say hello.")
            finally:
                thread.join()
                self.assertEqual(requests, [("/greeting", "identity", {"prompt": "Say hello."})])

    def test_returns_a_greeting(self):
        self.assertEqual(self.request(200, b'{"greeting":" Hello! "}'), "Hello!")

    def test_rejects_responses_the_actor_contract_does_not_allow(self):
        for status, body, headers, error in (
            (302, b"", {"Location": "/other"}, "HTTP 302"),
            (200, b"", {"Content-Encoding": "gzip"}, "unsupported content encoding"),
            (200, b"x" * (MAX_GREETING_BYTES + 1), {}, "exceeded the size limit"),
            (200, b"not JSON", {}, "invalid JSON"),
            (200, b'{"greeting":""}', {}, "empty greeting"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, error):
                self.request(status, body, headers)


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
