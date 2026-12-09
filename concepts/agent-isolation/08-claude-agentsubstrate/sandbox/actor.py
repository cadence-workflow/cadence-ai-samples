"""HTTP entry point inside a Substrate actor. No shell or path API."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from fixture import READ, REPLACE, run_tool

GREETING = Path("/tmp/greeting.txt")


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/greeting":
            self.send_error(404)
            return
        self.reply(run_tool(GREETING, READ, {}))

    def do_PUT(self):
        if self.path != "/greeting":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048:
                raise ValueError
            args = json.loads(self.rfile.read(length))
        except ValueError:
            self.send_error(400)
            return
        self.reply(run_tool(GREETING, REPLACE, args))

    def reply(self, result):
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("", 8080), FixtureHandler).serve_forever()
