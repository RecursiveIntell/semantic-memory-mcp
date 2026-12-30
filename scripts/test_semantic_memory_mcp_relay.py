#!/usr/bin/env python3
"""Focused unit tests for the stdio/Streamable HTTP MCP relay."""
from __future__ import annotations

import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RELAY_PATH = Path(__file__).with_name("semantic-memory-mcp-relay.py")
spec = importlib.util.spec_from_file_location("semantic_memory_mcp_relay", RELAY_PATH)
assert spec is not None and spec.loader is not None
relay = importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name] = relay
spec.loader.exec_module(relay)


class RelayTests(unittest.TestCase):
    def test_accepts_only_loopback_http_mcp_url(self) -> None:
        self.assertEqual(relay.validate_url("http://127.0.0.1:17540/mcp").hostname, "127.0.0.1")
        for url in ("https://127.0.0.1/mcp", "http://localhost/mcp", "http://192.168.1.2/mcp", "http://127.0.0.1/mcp/", "http://127.0.0.1/other"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    relay.validate_url(url)

    def test_token_file_requires_private_permissions_and_strips_one_newline(self) -> None:
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("secret-token\n")
            path = f.name
        try:
            os.chmod(path, 0o600)
            self.assertEqual(relay.read_token(path), "secret-token")
            os.chmod(path, 0o644)
            with self.assertRaises(ValueError):
                relay.read_token(path)
        finally:
            os.unlink(path)

    def test_json_response_and_session_id_are_retained(self) -> None:
        response = relay.ResponseData(b'{"jsonrpc":"2.0","id":1}', "application/json", "sid-1")
        client = mock.Mock(session_id=None)
        client.request.return_value = response
        out = io.BytesIO()
        relay.forward_message(client, b'{"jsonrpc":"2.0","id":1}', "jsonl", out)
        self.assertEqual(out.getvalue(), b'{"jsonrpc":"2.0","id":1}\n')
        self.assertEqual(response.session_id, "sid-1")
        self.assertEqual(client.session_id, "sid-1")

    def test_notification_allows_empty_success_response_without_stdout_frame(self) -> None:
        client = mock.Mock(session_id=None)
        client.request.return_value = relay.ResponseData(b"", "application/json", None)
        out = io.BytesIO()
        relay.forward_message(
            client,
            b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}',
            "jsonl",
            out,
        )
        self.assertEqual(out.getvalue(), b"")

    def test_sse_data_events_are_json_outputs(self) -> None:
        body = b"event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":1}\n\ndata: {\"jsonrpc\":\"2.0\",\"id\":2}\n\n"
        out = io.BytesIO()
        relay.write_response(relay.ResponseData(body, "text/event-stream", None), "content-length", out)
        self.assertEqual(out.getvalue(), b"Content-Length: 24\r\n\r\n{\"jsonrpc\":\"2.0\",\"id\":1}Content-Length: 24\r\n\r\n{\"jsonrpc\":\"2.0\",\"id\":2}")

    def test_content_length_parser_bounds_frames(self) -> None:
        body = b'{"jsonrpc":"2.0","id":1}'
        frame = b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        self.assertEqual(relay.parse_content_length_stream(frame, 0), (body, len(frame)))
        with self.assertRaises(ValueError):
            relay.parse_content_length_stream(b"Content-Length: -1\r\n\r\n", 0)
        with self.assertRaises(ValueError):
            relay.parse_content_length_stream(f"Content-Length: {relay.MAX_CONTENT_LENGTH + 1}\r\n\r\n".encode(), 0)


if __name__ == "__main__":
    unittest.main()
