#!/usr/bin/env python3
"""Strict stdio-to-authenticated Streamable HTTP MCP relay (stdlib only)."""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import stat
import sys
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

MAX_CONTENT_LENGTH = 16 * 1024 * 1024


@dataclass
class ResponseData:
    body: bytes
    content_type: str
    session_id: Optional[str]


def validate_url(value: str):
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname is None or parsed.path != "/mcp" or parsed.query or parsed.fragment:
        raise ValueError("URL must be loopback http://.../mcp")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError as exc:
        raise ValueError("URL host must be a loopback IP address") from exc
    if not address.is_loopback or parsed.username or parsed.password:
        raise ValueError("URL host must be a loopback IP address")
    return parsed


def read_token(path: str) -> str:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or st.st_mode & 0o077:
        raise ValueError("token file must be a private regular file")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("token file must be a private regular file")
    with open(path, "rb") as f:
        raw = f.read(4097)
    if len(raw) > 4096:
        raise ValueError("token file is too large")
    token = raw.decode("utf-8").rstrip("\r\n")
    if not token or any(c in token for c in "\r\n"):
        raise ValueError("token file contains invalid token")
    return token


def parse_content_length_stream(data: bytes, pos: int):
    end = data.find(b"\r\n\r\n", pos)
    if end == -1:
        return None
    length = None
    for line in data[pos:end].decode("ascii").split("\r\n"):
        if line.lower().startswith("content-length:"):
            try:
                length = int(line.split(":", 1)[1].strip())
            except ValueError as exc:
                raise ValueError("invalid Content-Length header") from exc
    if length is None or length < 0:
        raise ValueError("invalid Content-Length header")
    if length > MAX_CONTENT_LENGTH:
        raise ValueError("Content-Length exceeds maximum frame size")
    start, finish = end + 4, end + 4 + length
    return None if finish > len(data) else (data[start:finish], finish)


def write_frame(message: bytes, mode: str, out) -> None:
    if mode == "content-length":
        out.write(f"Content-Length: {len(message)}\r\n\r\n".encode("ascii") + message)
    else:
        out.write(message.rstrip() + b"\n")
    out.flush()


def write_response(response: ResponseData, mode: str, out) -> None:
    content_type = response.content_type.lower()
    if "text/event-stream" in content_type:
        for event in response.body.split(b"\n\n"):
            data = b"\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith(b"data:"))
            if data:
                json.loads(data)
                write_frame(data, mode, out)
    else:
        json.loads(response.body)
        write_frame(response.body, mode, out)


class HttpClient:
    def __init__(self, parsed, token: str):
        self.parsed, self.token, self.session_id = parsed, token, None
        self.last_headers = {}

    def request(self, body: bytes) -> ResponseData:
        conn = http.client.HTTPConnection(self.parsed.hostname, self.parsed.port or 80, timeout=30)
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["MCP-Session-Id"] = self.session_id
        self.last_headers = headers
        try:
            conn.request("POST", "/mcp", body=body, headers=headers)
            response = conn.getresponse()
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("HTTP request failed")
            session_id = response.getheader("MCP-Session-Id")
            if session_id:
                self.session_id = session_id
            return ResponseData(response.read(MAX_CONTENT_LENGTH + 1), response.getheader("Content-Type", "application/json"), session_id)
        finally:
            conn.close()


def forward_message(client, message: bytes, mode: str, out) -> None:
    if len(message) > MAX_CONTENT_LENGTH:
        raise ValueError("message exceeds maximum frame size")
    request = json.loads(message)
    response = client.request(message)
    if response.session_id:
        client.session_id = response.session_id
    # JSON-RPC notifications deliberately carry no id and must not produce a
    # stdio response frame, even when the HTTP transport returns an empty 2xx.
    if isinstance(request, dict) and "id" not in request:
        return
    write_response(response, mode, out)


def main() -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--token-file", required=True)
    args = parser.parse_args()
    try:
        parsed = validate_url(args.url)
        token = read_token(args.token_file)
        client = HttpClient(parsed, token)
        buffer, mode = b"", None
        while True:
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                break
            buffer += chunk
            while buffer:
                if buffer.lower().startswith(b"content-length:"):
                    result = parse_content_length_stream(buffer, 0)
                    if result is None:
                        break
                    message, end = result
                    current = "content-length"
                else:
                    end = buffer.find(b"\n")
                    if end < 0:
                        break
                    message, end = buffer[:end].strip(), end + 1
                    if not message:
                        buffer = buffer[end:]
                        continue
                    current = "jsonl"
                mode = mode or current
                if current != mode:
                    raise ValueError("mixed stdio framing is not allowed")
                forward_message(client, message, mode, sys.stdout.buffer)
                buffer = buffer[end:]
        return 0
    except Exception:
        # Never include exception text: HTTP/library errors can contain headers
        # or other material supplied by an untrusted peer.
        print("semantic-memory-mcp-relay: relay failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
