#!/usr/bin/env python3
"""A fake esr agent for tests and for trying the example apps: speaks the
library side of the local channel (docs/contracts.md §7.1, §7.2) over a real
Unix socket and, optionally, over TCP with a link token.

As a module (Python tests):

    agent = FakeAgent({"status": 200, "body": {...LocalResolveResponse...}})
    agent.listen_unix("/tmp/x/agent.sock"); port = agent.listen_tcp(token="esrl_test")
    ...; agent.requests  -> recorded requests; agent.close()

As a command (examples, smoke tests of the other languages):

    fake_agent.py --sock /tmp/x/agent.sock [--tcp 127.0.0.1:0 --token esrl_test]
                  [--response answer.json] [--record requests.jsonl]

prints one line `ready sock=<path> tcp=<host:port>` when it listens and serves
until it is terminated. `answer.json` holds {"status": …, "body": …}, the
answer to POST /v1/resolve; without it a small demo answer is used.

Standard library only. Never use this outside tests: it has no peer check.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import signal
import socket
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

CONTROL_PATHS = ("/v1/login", "/v1/logout", "/v1/org", "/v1/environment", "/v1/link")

DEMO_RESPONSE = {"status": 200, "body": {
    "project": "shop", "version": "main", "environment": "development",
    "values": [
        {"name": "DATABASE_URL", "value": "postgres://demo:demo@db.internal/shop", "kind": "secret", "env_inject": True},
        {"name": "DEBUG", "value": "true", "kind": "config", "env_inject": False},
        {"name": "HOSTS", "value": "a.example, b.example", "kind": "config", "env_inject": False},
        {"name": "SERVICE_TOKEN", "value": "demo-service-token", "kind": "secret", "env_inject": False},
    ],
    "missing_user_values": []}}


def _error(status: int, code: str, message: str) -> tuple[int, Any]:
    return status, {"error": {"code": code, "message": message}}


class FakeAgent:
    """`response` answers POST /v1/resolve: {"status", "body"} — or
    {"raw": "bytes to send instead of HTTP"} to simulate a broken peer.
    `overrides_status=0` never answers POST /v1/overrides (a hanging agent)."""

    def __init__(self, response: dict | None = None, *, environment: str = "development",
                 overrides_status: int = 204) -> None:
        self.response = DEMO_RESPONSE if response is None else response
        self.environment = environment
        self.overrides_status = overrides_status
        self.requests: list[dict] = []
        self.record_path: str | None = None
        self.token: str | None = None
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._servers: list[socketserver.BaseServer] = []

    # ---- listening
    def listen_unix(self, path: str) -> str:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        if os.path.lexists(path):
            os.unlink(path)
        server = _UnixServer(path, _Handler)
        os.chmod(path, 0o600)
        self._serve(server, "unix")
        return path

    def listen_tcp(self, host: str = "127.0.0.1", port: int = 0, *, token: str = "esrl_test") -> int:
        self.token = token
        server = _TCPServer((host, port), _Handler)
        self._serve(server, "tcp")
        return server.server_address[1]

    def _serve(self, server: Any, transport: str) -> None:
        server.fake, server.transport = self, transport
        self._servers.append(server)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self._closing.set()
        for server in self._servers:
            server.shutdown()
            server.server_close()
            if isinstance(server, _UnixServer):
                try:
                    os.unlink(server.server_address)
                except OSError:
                    pass
        self._servers = []

    # ---- recorded requests
    def count(self, path: str) -> int:
        with self._lock:
            return sum(1 for r in self.requests if r["path"] == path)

    def of(self, path: str) -> list[dict]:
        with self._lock:
            return [r for r in self.requests if r["path"] == path]

    def _record(self, entry: dict) -> None:
        with self._lock:
            self.requests.append(entry)
            if self.record_path:
                with open(self.record_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, sort_keys=True) + "\n")

    # ---- the protocol
    def answer(self, transport: str, method: str, path: str, authorization: str | None, body: Any) -> tuple[int, Any]:
        if transport == "tcp":
            expected = "Bearer " + (self.token or "")
            if authorization is None or not hmac.compare_digest(authorization.encode(), expected.encode()):
                return _error(401, "invalid_link_token", "missing or wrong link token")
            if path in CONTROL_PATHS:
                return _error(403, "forbidden", "control requests are served on the Unix socket only")
        if (method, path) == ("GET", "/v1/status"):
            return 200, {"agent_version": "0.0.0-fake", "protocol": 1, "mode": "user", "signed_in": True,
                         "server": "https://esr.example.com", "user_email": "dev@example.com", "org": "acme",
                         "environment": self.environment}
        if (method, path) == ("POST", "/v1/resolve"):
            if not isinstance(body, dict) or not isinstance(body.get("project"), str) or not isinstance(body.get("version"), str):
                return _error(400, "bad_request", "project and version are required")
            return self.response["status"], self.response.get("body")
        if (method, path) == ("POST", "/v1/overrides"):
            if not isinstance(body, dict) or not isinstance(body.get("fields"), list):
                return _error(400, "bad_request", "fields is required")
            if self.overrides_status != 204:
                return _error(self.overrides_status, "internal", "override report failed")
            return 204, None
        return _error(404, "not_found", "not found")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # quiet
        pass

    def _handle(self) -> None:
        fake: FakeAgent = self.server.fake  # type: ignore[attr-defined]
        transport: str = self.server.transport  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            body = None
        authorization = self.headers.get("Authorization")
        fake._record({"transport": transport, "method": self.command, "path": self.path, "body": body,
                      "host": self.headers.get("Host"), "authorization": authorization,
                      "content_type": self.headers.get("Content-Type")})
        if self.path == "/v1/overrides" and fake.overrides_status == 0:
            fake._closing.wait(20)
            self.close_connection = True
            return
        if self.path == "/v1/resolve" and "raw" in fake.response and (transport == "unix" or authorization):
            self.wfile.write(fake.response["raw"].encode("utf-8"))
            self.close_connection = True
            return
        status, answer = fake.answer(transport, self.command, self.path, authorization, body)
        payload = b"" if status == 204 else json.dumps(answer).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.close_connection = True
        try:
            self.end_headers()
            if payload:
                self.wfile.write(payload)
        except ConnectionError:
            pass  # the client has gone

    do_GET = do_POST = do_DELETE = do_PUT = _handle


class _TCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self) -> tuple[socket.socket, Any]:
        request, _ = super().get_request()
        return request, ("unix", 0)  # BaseHTTPRequestHandler wants an address pair


def main() -> None:
    ap = argparse.ArgumentParser(description="fake esr agent for tests and examples")
    ap.add_argument("--sock", help="path of the Unix socket to serve")
    ap.add_argument("--tcp", help="host:port of the TCP listener (port 0 = any free port)")
    ap.add_argument("--token", default="esrl_test", help="link token required over TCP")
    ap.add_argument("--response", help='JSON file {"status": …, "body": …} answering POST /v1/resolve')
    ap.add_argument("--record", help="append every request as a JSON line to this file")
    args = ap.parse_args()
    if not args.sock and not args.tcp:
        ap.error("give --sock and/or --tcp")
    response = None
    if args.response:
        with open(args.response, encoding="utf-8") as f:
            response = json.load(f)
    agent = FakeAgent(response)
    agent.record_path = args.record
    tcp = ""
    if args.sock:
        agent.listen_unix(args.sock)
    if args.tcp:
        host, _, port = args.tcp.rpartition(":")
        tcp = "%s:%d" % (host, agent.listen_tcp(host, int(port), token=args.token))
    print("ready sock=%s tcp=%s" % (args.sock or "", tcp), flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()
    agent.close()


if __name__ == "__main__":
    main()
