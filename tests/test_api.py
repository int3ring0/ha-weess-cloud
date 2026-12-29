"""Offline tests for login and token renewal against a simulated WEESS server.

Needs aiohttp (only for its exception classes); skipped without it.
"""

from __future__ import annotations

import asyncio
import importlib
import struct
import sys
import types
import unittest
from pathlib import Path

try:
    import aiohttp  # noqa: F401
except ImportError:  # pragma: no cover
    aiohttp = None

PACKAGE_DIR = Path(__file__).parents[1] / "custom_components" / "weess_cloud"


def load_api():
    # Import api.py without running the package __init__ (which needs Home Assistant).
    package = types.ModuleType("weess_cloud")
    package.__path__ = [str(PACKAGE_DIR)]
    sys.modules["weess_cloud"] = package
    return importlib.import_module("weess_cloud.api"), importlib.import_module("weess_cloud.proto")


def frame(payload: bytes, flag: int = 0) -> bytes:
    return bytes([flag]) + len(payload).to_bytes(4, "big") + payload


class FakeResponse:
    def __init__(self, body: bytes, headers: dict | None = None, status: int = 200) -> None:
        self.body, self.headers, self.status = body, headers or {}, status

    async def read(self) -> bytes:
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None


class FakeServer:
    """Issues tokens tok1, tok2, ...; only the newest token is accepted."""

    def __init__(self, proto, reject_login: bool = False, always_expired: bool = False) -> None:
        self.proto = proto
        self.reject_login = reject_login
        self.always_expired = always_expired
        self.logins = 0
        self.valid: str | None = None
        self.calls: list[tuple[str, str | None]] = []

    def post(self, url, data, headers, timeout):
        method = url.rsplit("/", 1)[-1]
        token = headers.get("authorization")
        self.calls.append((method, token))
        assert headers["x-custom-language"] in {"de-de", "en-us", "zh-cn"}
        return FakeResponse(*self._answer(method, token))

    def _answer(self, method, token):
        p = self.proto
        if method == "Login":
            if self.reject_login:
                return b"", {"grpc-status": "16", "grpc-message": "Unauthenticated"}
            self.logins += 1
            self.valid = f"tok{self.logins}"
            access = p.string(1, self.valid) + p.number(2, 3600)
            return frame(p.blob(1, access)) + frame(b"grpc-status: 0\r\n", 0x80), {}
        if self.always_expired or token != self.valid:
            # What my.weess.com answers for a missing, invalid or expired token.
            return b"", {"grpc-status": "16", "grpc-message": "Unauthenticated"}
        node = b"\x19" + struct.pack("<d", 0.8) + p.number(4, 3) + p.string(5, "kW")
        link = p.number(1, 1) + p.number(2, 3) + p.number(3, 1)
        return frame(p.blob(1, node) + p.blob(2, link)) + frame(b"grpc-status: 0\r\n", 0x80), {}


@unittest.skipIf(aiohttp is None, "aiohttp not installed")
class TokenRenewalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.api, self.proto = load_api()

    def client(self, server):
        return self.api.WeessClient(server, "user@example.invalid", "0" * 64, 1234, "Europe/Berlin", "de")

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_first_call_logs_in(self) -> None:
        server = FakeServer(self.proto)
        flow = self.run_async(self.client(server).flow())
        self.assertAlmostEqual(flow["grid_import_kw"], 0.8)
        self.assertEqual(server.logins, 1)

    def test_expired_token_renews_once_and_retries(self) -> None:
        server = FakeServer(self.proto)
        client = self.client(server)

        async def scenario():
            await client.flow()
            server.valid = "rotated-by-server"  # token expires
            return await client.flow()

        flow = self.run_async(scenario())
        self.assertAlmostEqual(flow["grid_import_kw"], 0.8)
        self.assertEqual(server.logins, 2)
        self.assertEqual(server.calls[-1], ("EnergyFlow", "tok2"))

    def test_concurrent_calls_share_one_renewal(self) -> None:
        server = FakeServer(self.proto)
        client = self.client(server)

        async def scenario():
            await client.flow()
            server.valid = "rotated-by-server"
            return await asyncio.gather(*(client.flow() for _ in range(5)))

        results = self.run_async(scenario())
        self.assertEqual(len(results), 5)
        self.assertEqual(server.logins, 2)

    def test_rejected_login_is_auth_error(self) -> None:
        server = FakeServer(self.proto, reject_login=True)
        with self.assertRaises(self.api.WeessAuthError):
            self.run_async(self.client(server).flow())

    def test_unknown_account_code_is_auth_error(self) -> None:
        server = FakeServer(self.proto)
        server._answer = lambda method, token: (b"", {"grpc-status": "10102004"})
        with self.assertRaises(self.api.WeessAuthError):
            self.run_async(self.client(server).flow())

    def test_token_rejected_after_new_login_is_auth_error(self) -> None:
        server = FakeServer(self.proto, always_expired=True)
        with self.assertRaises(self.api.WeessAuthError):
            self.run_async(self.client(server).flow())
        self.assertEqual(server.logins, 2)

    def test_other_grpc_error_is_not_auth_error(self) -> None:
        server = FakeServer(self.proto)
        server._answer = lambda method, token: (
            b"", {"grpc-status": "3", "grpc-message": "missing header X-Custom-Language"}
        )
        with self.assertRaises(self.api.WeessError) as ctx:
            self.run_async(self.client(server).flow())
        self.assertNotIsInstance(ctx.exception, self.api.WeessAuthError)
        self.assertIn("X-Custom-Language", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
