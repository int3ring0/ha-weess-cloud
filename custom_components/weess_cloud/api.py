"""Client for the WEESS Cloud gRPC-Web endpoints observed in December 2026."""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import date

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import HISTORY_POINTS, PLANT_SERVICE, TELEMETRY_SERVICE, USER_SERVICE
from .proto import (
    blob,
    decode_flow,
    decode_history,
    decode_stations,
    fields,
    grpc_frame,
    grpc_web_response,
    messages,
    number,
    string,
    text,
)

BASE_URL = "https://my.weess.com"
TIMEOUT = ClientTimeout(total=30)
# gRPC status codes that mean the credentials or the token are not accepted.
AUTH_STATUSES = {7, 16}
# WEESS answers Login with its own business codes; 101020xx come from the user
# service (10102004 = account does not exist, observed 2026-12-12).
USER_ERROR_CODES = range(10102000, 10103000)
PORTAL_LANGUAGES = {"de": "de-de", "en": "en-us", "zh": "zh-cn"}


class WeessError(Exception):
    """Cloud call failed."""


class WeessAuthError(WeessError):
    """The credentials were rejected."""


def password_digest(password: str) -> str:
    """Return the SHA-256 hex digest the portal sends instead of the password."""
    return hashlib.sha256(password.encode()).hexdigest()


class WeessClient:
    def __init__(
        self,
        session: ClientSession,
        email: str,
        password_hash: str,
        station_id: int | None,
        time_zone: str = "Europe/Berlin",
        language: str = "de",
    ) -> None:
        self._session = session
        self._email = email
        self._password_hash = password_hash
        self.station_id = station_id
        self.time_zone = time_zone
        # The portal sends its UI locale; the server rejects requests without it.
        self.language = PORTAL_LANGUAGES.get(language.split("-")[0].lower(), "en-us")
        self._access_token: str | None = None
        self._login_lock = asyncio.Lock()

    def _headers(self, token: str | None) -> dict[str, str]:
        headers = {
            "content-type": "application/grpc-web+proto",
            "accept": "*/*",
            "x-grpc-web": "1",
            "x-custom-platform": "3",
            "x-custom-version": "v1.0.0",
            "x-custom-timezone": self.time_zone,
            "x-custom-uuid": f"uuid-{int(time.time() * 1000)}",
            "x-custom-language": self.language,
        }
        if token:
            headers["authorization"] = token
        return headers

    async def _post(self, service: str, method: str, payload: bytes, token: str | None):
        """Send one request; return (http_status, payload, grpc_status, grpc_message)."""
        try:
            async with self._session.post(
                f"{BASE_URL}/{service}/{method}",
                data=grpc_frame(payload),
                headers=self._headers(token),
                timeout=TIMEOUT,
            ) as response:
                body = await response.read()
                status = response.status
                response_headers = dict(response.headers)
        except (ClientError, TimeoutError) as err:
            raise WeessError(f"{method}: {type(err).__name__}") from err
        if status != 200:
            return status, b"", None, ""
        try:
            data, grpc_status, grpc_message = grpc_web_response(body, response_headers)
        except (ValueError, UnicodeError) as err:
            raise WeessError(f"{method}: invalid gRPC-Web response") from err
        return status, data, grpc_status, grpc_message

    async def _call(self, service: str, method: str, payload: bytes) -> bytes:
        """Call an authenticated method, logging in again once if the token expired."""
        for attempt in range(2):
            token = await self._token()
            status, data, grpc_status, grpc_message = await self._post(
                service, method, payload, token
            )
            expired = status == 401 or grpc_status == 16
            if expired:
                # Only drop the token if no concurrent call has already renewed it.
                if self._access_token == token:
                    self._access_token = None
                if attempt == 0:
                    continue
                raise WeessAuthError(f"{method}: token rejected after new login")
            if status != 200:
                raise WeessError(f"{method}: HTTP {status}")
            if grpc_status:
                detail = f" ({grpc_message})" if grpc_message else ""
                raise WeessError(f"{method}: gRPC status {grpc_status}{detail}")
            return data
        raise AssertionError("unreachable")

    async def _token(self) -> str:
        async with self._login_lock:
            if not self._access_token:
                self._access_token = await self._login()
            return self._access_token

    async def _login(self) -> str:
        # Identifier{type=EMAIL(2), email{account}}, type=PASSWORD(1), Password{sha256}.
        identifier = number(1, 2) + blob(2, string(1, self._email))
        request = blob(1, identifier) + number(2, 1) + blob(3, string(1, self._password_hash))
        status, data, grpc_status, grpc_message = await self._post(
            USER_SERVICE, "Login", request, None
        )
        if status in (401, 403) or grpc_status in AUTH_STATUSES or grpc_status in USER_ERROR_CODES:
            raise WeessAuthError(f"Login rejected (status {grpc_status or status})")
        if status != 200:
            raise WeessError(f"Login: HTTP {status}")
        if grpc_status:
            raise WeessError(f"Login: gRPC status {grpc_status} ({grpc_message})")
        try:
            access = messages(fields(data), 1)
            token = text(access[0], 1) if access else ""
        except ValueError as err:
            raise WeessError("Login: invalid response") from err
        if not token:
            raise WeessError("Login returned no access token")
        return token

    async def login(self) -> None:
        """Log in now (used by the config flow to check credentials)."""
        async with self._login_lock:
            self._access_token = await self._login()

    async def stations(self) -> list[dict]:
        """List the account's stations: ListStations{type=DISTRIBUTED(1)}."""
        data = await self._call(PLANT_SERVICE, "ListStations", number(1, 1))
        return decode_stations(data)

    async def flow(self) -> dict:
        data = await self._call(PLANT_SERVICE, "EnergyFlow", number(1, self.station_id))
        return decode_flow(data)

    async def history_month(self, month: date) -> dict:
        # Period.MONTH=3, Duration(value=1, unit=DAY=3).
        duration = number(1, 1) + number(2, 3)
        payload = (
            number(1, self.station_id)
            + number(2, 3)
            + blob(3, duration)
            + string(4, month.strftime("%Y-%m"))
            + string(5, self.time_zone)
            + b"".join(string(6, point) for point in HISTORY_POINTS)
        )
        data = await self._call(TELEMETRY_SERVICE, "StationHistorical", payload)
        return decode_history(data)
