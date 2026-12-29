"""WEESS Cloud Home Assistant integration."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import WeessAuthError, WeessClient, WeessError, password_digest
from .const import (
    CONF_EMAIL,
    CONF_HISTORY_START_YEAR,
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_STATION_ID,
    DOMAIN,
    HISTORY_POINTS,
)
from .proto import day_index, energy_kwh, is_energy_unit, series_value

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor"]
IMPORT_RETRY = timedelta(hours=1)

type WeessConfigEntry = ConfigEntry[WeessCoordinator]


def statistic_id(station_id: int, key: str) -> str:
    return f"{DOMAIN}:station_{station_id}_{key.lower()}"


class WeessCoordinator(DataUpdateCoordinator[dict]):
    config_entry: WeessConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: WeessConfigEntry, client: WeessClient, first_year: int
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=5),
        )
        self.client = client
        self.first_year = first_year
        self.units: dict[str, str] = {}
        self._imported_through: date | None = None
        self._import_retry_after: datetime | None = None
        self._import_running = False

    async def _async_update_data(self) -> dict:
        try:
            flow = await self.client.flow()
            today = dt_util.now().date()
            history = await self.client.history_month(today)
        except WeessAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except (WeessError, ValueError) as err:
            raise UpdateFailed(str(err)) from err

        daily: dict[str, float] = {}
        index = day_index(history["times"], today.day)
        for key, series in history["points"].items():
            self.units[key] = series["unit"]
            value = series_value(series, index) if index is not None else None
            if value is None:
                continue
            daily[key] = energy_kwh(value, series["unit"]) if is_energy_unit(series["unit"]) else value

        self._maybe_start_import(today)
        return {"flow": flow, "daily": daily, "day": today}

    def _maybe_start_import(self, today: date) -> None:
        if self._import_running or self._imported_through == today - timedelta(days=1):
            return
        if self._import_retry_after and dt_util.utcnow() < self._import_retry_after:
            return
        self._import_running = True
        self.config_entry.async_create_background_task(
            self.hass,
            self._import_history(today),
            f"WEESS station {self.client.station_id} history import",
        )

    async def _last_sum(self, stat_id: str) -> tuple[datetime, float] | None:
        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, stat_id, True, {"sum"}
        )
        rows = last.get(stat_id)
        if not rows:
            return None
        return dt_util.utc_from_timestamp(rows[0]["start"]), rows[0]["sum"] or 0.0

    async def _import_history(self, today: date) -> None:
        """Import completed days as external kWh statistics.

        The first run reads every month from the start year. Later runs continue
        after the last imported day and only re-read the months they need.
        """
        try:
            station = self.client.station_id
            state: dict[str, tuple[datetime, float] | None] = {
                key: await self._last_sum(statistic_id(station, key)) for key in HISTORY_POINTS
            }
            known = [s[0] for s in state.values() if s]
            resume = (
                dt_util.as_local(min(known)).date().replace(day=1)
                if known
                else date(self.first_year, 1, 1)
            )
            records: dict[str, list] = {key: [] for key in HISTORY_POINTS}
            totals = {key: (s[1] if s else 0.0) for key, s in state.items()}
            month = resume
            while month <= today:
                history = await self.client.history_month(month)
                for index, label in enumerate(history["times"]):
                    tail = label.strip().split("-")[-1]
                    try:
                        local_day = month.replace(day=int(tail))
                    except ValueError:
                        continue
                    if local_day >= today:  # current day is still changing
                        continue
                    start = dt_util.as_utc(
                        datetime.combine(local_day, datetime.min.time(), dt_util.get_default_time_zone())
                    )
                    for key in HISTORY_POINTS:
                        series = history["points"].get(key)
                        if not series or not is_energy_unit(series["unit"]):
                            continue
                        last = state[key]
                        if last and start <= last[0]:
                            continue  # already imported
                        value = series_value(series, index)
                        if value is None:
                            continue
                        kwh = energy_kwh(value, series["unit"])
                        totals[key] += kwh
                        records[key].append({"start": start, "state": kwh, "sum": totals[key]})
                month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)

            for key, statistics in records.items():
                if not statistics:
                    continue
                async_add_external_statistics(
                    self.hass,
                    {
                        "statistic_id": statistic_id(station, key),
                        "source": DOMAIN,
                        "name": f"WEESS {HISTORY_POINTS[key]}",
                        "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
                        "unit_class": "energy",
                        "mean_type": StatisticMeanType.NONE,
                        "has_sum": True,
                    },
                    statistics,
                )
                _LOGGER.debug("Imported %s daily values for %s", len(statistics), key)
            self._imported_through = today - timedelta(days=1)
            self._import_retry_after = None
        except Exception:  # noqa: BLE001 - keep polling even if the import fails
            self._import_retry_after = dt_util.utcnow() + IMPORT_RETRY
            _LOGGER.exception("Could not import WEESS historical statistics")
        finally:
            self._import_running = False


async def async_setup_entry(hass: HomeAssistant, entry: WeessConfigEntry) -> bool:
    data = entry.data
    if CONF_PASSWORD in data:
        # Entries from the prototype stored the plain password; keep only the digest.
        new = {k: v for k, v in data.items() if k != CONF_PASSWORD}
        new[CONF_PASSWORD_HASH] = password_digest(data[CONF_PASSWORD])
        hass.config_entries.async_update_entry(entry, data=new)
        data = new
    client = WeessClient(
        async_get_clientsession(hass),
        data[CONF_EMAIL],
        data[CONF_PASSWORD_HASH],
        int(data[CONF_STATION_ID]),
        hass.config.time_zone,
        hass.config.language,
    )
    coordinator = WeessCoordinator(
        hass, entry, client, int(data.get(CONF_HISTORY_START_YEAR, dt_util.now().year))
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WeessConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
