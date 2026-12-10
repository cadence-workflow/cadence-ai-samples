"""HTTP entry point for the greeting agent inside a Substrate sandbox."""

import asyncio
import json
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer

from agents import Agent, OpenAIChatCompletionsModel, RunConfig, Runner
from openai import AsyncOpenAI

OLLAMA_BASE_URL = "http://ollama-egress-proxy.cadence-concept-01-c.svc.cluster.local:8080/v1"
MODEL = "qwen2.5:0.5b"


async def greet(prompt: str) -> str:
    async with AsyncOpenAI(
        base_url=OLLAMA_BASE_URL, api_key="ollama", max_retries=0, timeout=45
    ) as client:
        agent = Agent(
            name="Greeting assistant",
            instructions="Reply with a short, friendly greeting.",
            model=OpenAIChatCompletionsModel(model=MODEL, openai_client=client),
        )
        result = await Runner.run(agent, prompt, run_config=RunConfig(tracing_disabled=True))
    greeting = str(result.final_output or "").strip()
    if not greeting:
        raise RuntimeError("Model returned an empty greeting.")
    return greeting


class GreetingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/healthz":
            self.send_error(404)
            return
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if self.path != "/greeting":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            prompt = data.get("prompt") if isinstance(data, dict) else None
            if not isinstance(prompt, str) or not prompt.strip():
                raise ValueError
        except ValueError:
            self.send_error(400, "Expected a JSON body with a nonempty prompt.")
            return

        try:
            greeting = asyncio.run(greet(prompt))
        except Exception:
            logging.exception("Greeting agent failed")
            self.send_error(502, "Greeting agent failed; inspect the actor logs.")
            return
        body = json.dumps({"greeting": greeting}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("", 8080), GreetingHandler).serve_forever()
