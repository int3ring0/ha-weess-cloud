"""UI setup for WEESS Cloud."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .api import WeessAuthError, WeessClient, WeessError, password_digest
from .const import (
    CONF_EMAIL,
    CONF_HISTORY_START_YEAR,
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_STATION_ID,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class WeessConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._account: dict[str, Any] = {}
        self._stations: list[dict] = []

    def _client(self, email: str, password_hash: str, station_id: int | None) -> WeessClient:
        return WeessClient(
            async_get_clientsession(self.hass),
            email,
            password_hash,
            station_id,
            self.hass.config.time_zone,
            self.hass.config.language,
        )

    async def _guard(self, coro) -> tuple[Any, str | None]:
        """Run a cloud call; map failures to a config flow error key."""
        try:
            return await coro, None
        except WeessAuthError:
            return None, "invalid_auth"
        except WeessError as err:
            _LOGGER.debug("WEESS validation failed: %s", err)
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error while validating WEESS account")
            return None, "unknown"

    async def _validate(self, email: str, password_hash: str, station_id: int) -> str | None:
        """Log in and read the station once. Return an error key or None."""
        client = self._client(email, password_hash, station_id)
        _, error = await self._guard(client.flow())
        return error

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        this_year = dt_util.now().year
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password_hash = password_digest(user_input[CONF_PASSWORD])
            stations, error = await self._guard(
                self._client(email, password_hash, None).stations()
            )
            if not error and not stations:
                error = "no_stations"
            if error:
                errors["base"] = error
            else:
                self._account = {
                    CONF_EMAIL: email,
                    CONF_PASSWORD_HASH: password_hash,
                    CONF_HISTORY_START_YEAR: int(user_input[CONF_HISTORY_START_YEAR]),
                }
                self._stations = stations
                if len(stations) == 1:
                    return await self._create(stations[0])
                return await self.async_step_station()
        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_EMAIL, default=defaults.get(CONF_EMAIL, "")): str,
                vol.Required(CONF_PASSWORD): PASSWORD,
                vol.Required(
                    CONF_HISTORY_START_YEAR,
                    default=defaults.get(CONF_HISTORY_START_YEAR, this_year),
                ): NumberSelector(
                    NumberSelectorConfig(min=2015, max=this_year, step=1, mode=NumberSelectorMode.BOX)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_station(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the user pick one of several stations of the account."""
        if user_input is not None:
            chosen = int(user_input[CONF_STATION_ID])
            return await self._create(next(s for s in self._stations if s["id"] == chosen))
        options = [
            SelectOptionDict(value=str(s["id"]), label=f"{s['name'] or 'Station'} ({s['id']})")
            for s in self._stations
        ]
        return self.async_show_form(
            step_id="station",
            data_schema=vol.Schema(
                {vol.Required(CONF_STATION_ID): SelectSelector(SelectSelectorConfig(options=options))}
            ),
        )

    async def _create(self, station: dict) -> ConfigFlowResult:
        station_id = int(station["id"])
        await self.async_set_unique_id(f"station_{station_id}")
        self._abort_if_unique_id_configured()
        error = await self._validate(
            self._account[CONF_EMAIL], self._account[CONF_PASSWORD_HASH], station_id
        )
        if error:
            return self.async_abort(reason=error)
        return self.async_create_entry(
            title=f"WEESS {station['name'] or station_id}",
            data={**self._account, CONF_STATION_ID: station_id},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            password_hash = password_digest(user_input[CONF_PASSWORD])
            error = await self._validate(
                entry.data[CONF_EMAIL], password_hash, int(entry.data[CONF_STATION_ID])
            )
            if error:
                errors["base"] = error
            else:
                data = {k: v for k, v in entry.data.items() if k != CONF_PASSWORD}
                return self.async_update_reload_and_abort(
                    entry, data={**data, CONF_PASSWORD_HASH: password_hash}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )
