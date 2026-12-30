#!/usr/bin/env python3
"""Real-process smoke test for the authenticated Streamable HTTP MCP relay."""

from __future__ import annotations

import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BINARY = ROOT / "target" / "release" / "semantic-memory-mcp"
RELAY = ROOT / "scripts" / "semantic-memory-mcp-relay.py"


def free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_post(url: str, body: dict[str, object], token: str | None) -> tuple[int, bytes]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def wait_until_ready(url: str, token: str, process: subprocess.Popen[str]) -> None:
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "e2e-smoke", "version": "1"},
        },
    }
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read() if process.stderr else ""
            raise RuntimeError(f"server exited before readiness: {stderr}")
        try:
            status, _ = http_post(url, initialize, token)
            if status in {200, 202}:
                return
        except urllib.error.URLError:
            pass
        time.sleep(0.1)
    raise RuntimeError("server did not become ready within 20 seconds")


def main() -> int:
    binary = Path(sys.argv[1]) if len(sys.argv) == 2 else DEFAULT_BINARY
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit(f"release binary is not executable: {binary}")

    with tempfile.TemporaryDirectory(prefix="sm-mcp-e2e-") as temporary:
        root = Path(temporary)
        token_path = root / "mcp.token"
        token = "e2e-private-token"
        token_path.write_text(token + "\n", encoding="utf-8")
        token_path.chmod(0o600)
        port = free_loopback_port()
        url = f"http://127.0.0.1:{port}/mcp"
        server = subprocess.Popen(
            [
                str(binary),
                "--memory-dir",
                str(root / "memory"),
                "--embedder",
                "mock",
                "--mcp-http-port",
                str(port),
                "--mcp-http-token-file",
                str(token_path),
                "--http-only",
                "--tool-profile",
                "full",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_until_ready(url, token, server)
            unauthenticated_status, _ = http_post(
                url,
                {"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}},
                None,
            )
            if unauthenticated_status != 401:
                raise RuntimeError(f"unauthenticated endpoint returned {unauthenticated_status}, expected 401")

            relay = subprocess.Popen(
                [sys.executable, str(RELAY), "--url", url, "--token-file", str(token_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert relay.stdin is not None and relay.stdout is not None and relay.stderr is not None
            responses = []
            for message in (
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "relay-e2e", "version": "1"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            ):
                relay.stdin.write(json.dumps(message) + "\n")
                relay.stdin.flush()
                if "id" not in message:
                    continue
                ready, _, _ = select.select([relay.stdout], [], [], 10)
                if not ready:
                    relay.kill()
                    raise RuntimeError("relay did not answer while stdin remained open")
                responses.append(json.loads(relay.stdout.readline()))
            relay.stdin.close()
            if relay.wait(timeout=10) != 0:
                raise RuntimeError(f"relay failed: {relay.stderr.read()}")
            tools = next((response for response in responses if response.get("id") == 2), None)
            if tools is None:
                raise RuntimeError(f"relay did not return tools/list response: {responses}")
            names = {tool["name"] for tool in tools["result"]["tools"]}
            if "sm_search" not in names:
                raise RuntimeError(f"sm_search missing from relayed tools: {sorted(names)}")
            print("streamable MCP relay E2E: PASS")
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
