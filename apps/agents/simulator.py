"""
Agent simulator — a simple HTTP server that mimics real host agents.
Configurable failure and timeout rates via env vars.
Run as: python -m apps.agents.simulator
"""
import json
import os
import random
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

FAILURE_RATE = float(os.environ.get("AGENT_FAILURE_RATE", "0.15"))
TIMEOUT_RATE = float(os.environ.get("AGENT_TIMEOUT_RATE", "0.08"))
DISCONNECT_RATE = float(os.environ.get("AGENT_DISCONNECT_RATE", "0.05"))
PORT = int(os.environ.get("AGENT_PORT", "8001"))


class AgentHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Suppress default HTTP logging; structured logging used instead
        pass

    def do_POST(self):
        if self.path != "/execute":
            self._respond(404, {"error": "not found"})
            return

        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))

        host = body.get("host", "unknown")
        command_type = body.get("command_type", "UNKNOWN")
        execution_id = body.get("execution_id", "?")

        roll = random.random()

        # Simulate connection drop — no response at all
        if roll < DISCONNECT_RATE:
            print(f"[SIMULATOR] DISCONNECT  host={host} exec={execution_id}")
            self.connection.close()
            return

        # Simulate slow/timeout response
        if roll < DISCONNECT_RATE + TIMEOUT_RATE:
            print(f"[SIMULATOR] TIMEOUT     host={host} exec={execution_id}")
            time.sleep(35)  # exceeds client timeout
            self._respond(504, {"error": "gateway timeout"})
            return

        # Simulate transient server error
        if roll < DISCONNECT_RATE + TIMEOUT_RATE + FAILURE_RATE:
            print(f"[SIMULATOR] 500         host={host} exec={execution_id}")
            self._respond(500, {"error": "internal agent error"})
            return

        # Success — simulate execution time
        exec_time = random.uniform(0.1, 1.5)
        time.sleep(exec_time)

        output = f"[{host}] {command_type} completed in {exec_time:.2f}s"
        print(f"[SIMULATOR] SUCCESS     host={host} exec={execution_id}")
        self._respond(200, {"status": "ok", "output": output})

    def _respond(self, code: int, body: dict):
        payload = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main():
    server = HTTPServer(("0.0.0.0", PORT), AgentHandler)
    print(f"[SIMULATOR] Agent simulator running on port {PORT}")
    print(f"[SIMULATOR] failure={FAILURE_RATE:.0%} timeout={TIMEOUT_RATE:.0%} "
          f"disconnect={DISCONNECT_RATE:.0%}")
    server.serve_forever()


if __name__ == "__main__":
    main()
