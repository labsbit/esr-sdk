"""Client of the local channel (docs/contracts.md §7.1, §7.2): HTTP/1.1 with
JSON bodies over the agent's Unix socket or, for containers, over TCP with a
link token. Standard library only.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
from typing import Any, Mapping
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 2.0  # seconds to connect
RESPONSE_TIMEOUT = 30.0  # seconds for the response
REPORT_TIMEOUT = 2.0  # override report and status lookup: best effort
MAX_BODY = 64 * 1024 * 1024
USER_AGENT = "esr-python/1"


class ConnectError(Exception):
    """No connection to the agent. `reason` is short and has no values."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProtocolError(Exception):
    """Connected, but no usable HTTP answer (timeout, hang-up, garbage)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Agent:
    """Where the agent listens. Exactly one of `sock` / `url` is set."""

    def __init__(self, *, sock: str | None = None, url: str | None = None, token: str | None = None) -> None:
        self.sock = sock
        self.url = url
        self.token = token
        self._host = ""
        self._port = 0
        self._base = ""
        if url is not None:
            parts = urlsplit(url)
            try:
                port = parts.port
            except ValueError:
                port = -1
            if (parts.scheme != "http" or not parts.hostname or port == -1 or parts.query or parts.fragment
                    or parts.username is not None):
                raise ConnectError("ESR_AGENT_URL must look like http://host:port")
            self._host = parts.hostname
            self._port = port or 80
            self._base = parts.path.rstrip("/")

    @property
    def address(self) -> str:
        """For messages: the socket path or the URL."""
        return self.sock if self.sock is not None else (self.url or "").rstrip("/")

    def request(self, method: str, path: str, body: Any = None, *,
                response_timeout: float = RESPONSE_TIMEOUT) -> tuple[int, Any]:
        """Returns (status, decoded JSON body or None if it is not JSON).

        Raises ConnectError or ProtocolError.
        """
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT, "Connection": "close"}
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.sock is None and self.token:
            headers["Authorization"] = "Bearer " + self.token
        conn = _Connection(self, response_timeout)
        try:
            try:
                conn.request(method, self._base + path, body=payload, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()  # raises IncompleteRead on a truncated body
                status = resp.status
            except ConnectError:
                raise
            except socket.timeout:
                raise ProtocolError("no answer within %g seconds" % response_timeout) from None
            except (http.client.HTTPException, OSError, ValueError):
                raise ProtocolError("the connection broke before a complete answer arrived") from None
        finally:
            conn.close()
        if len(raw) > MAX_BODY:
            raise ProtocolError("the answer is too large")
        try:
            decoded = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, RecursionError):
            decoded = None
        return status, decoded


class _Connection(http.client.HTTPConnection):
    def __init__(self, agent: Agent, response_timeout: float) -> None:
        if agent.sock is not None:
            super().__init__("esr-agent")  # host name used over the socket (§7.1)
        else:
            super().__init__(agent._host, agent._port)
        self._agent = agent
        self._response_timeout = response_timeout

    def connect(self) -> None:
        agent = self._agent
        try:
            if agent.sock is not None:
                if not hasattr(socket, "AF_UNIX"):
                    raise ConnectError("Unix sockets are not available on this platform; use ESR_AGENT_URL")
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    s.settimeout(CONNECT_TIMEOUT)
                    s.connect(agent.sock)
                except BaseException:
                    s.close()
                    raise
            else:
                s = socket.create_connection((agent._host, agent._port), CONNECT_TIMEOUT)
        except socket.timeout:
            raise ConnectError("no connection within %g seconds" % CONNECT_TIMEOUT) from None
        except FileNotFoundError:
            raise ConnectError("no socket there") from None
        except ConnectionRefusedError:
            raise ConnectError("nothing is listening") from None
        except PermissionError:
            raise ConnectError("permission denied") from None
        except OSError as e:
            raise ConnectError(e.strerror or type(e).__name__) from None
        s.settimeout(self._response_timeout)
        self.sock = s


def find_agent(environ: Mapping[str, str]) -> Agent:
    """§7.1: ESR_AGENT_SOCK, then ESR_AGENT_URL (+ ESR_AGENT_TOKEN), then
    $HOME/.esr/agent.sock. Empty variables count as unset."""
    sock = environ.get("ESR_AGENT_SOCK")
    if sock:
        return Agent(sock=sock)
    url = environ.get("ESR_AGENT_URL")
    if url:
        return Agent(url=url, token=environ.get("ESR_AGENT_TOKEN") or None)
    home = environ.get("HOME") or environ.get("USERPROFILE") or os.path.expanduser("~")
    return Agent(sock=os.path.join(home, ".esr", "agent.sock"))
