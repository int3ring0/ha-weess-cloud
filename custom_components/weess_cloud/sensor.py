"""WEESS Cloud sensors."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import WeessConfigEntry, WeessCoordinator
from .const import DOMAIN, HISTORY_POINTS
from .proto import is_energy_unit

POWER = {
    "pv_kw": "PV-Leistung",
    "load_kw": "Verbrauchsleistung",
    "grid_import_kw": "Netzbezugsleistung",
    "grid_export_kw": "Netzeinspeiseleistung",
    "battery_charge_kw": "Batterieladeleistung",
    "battery_discharge_kw": "Batterieentladeleistung",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WeessConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    station_id = coordinator.client.station_id
    entities: list[SensorEntity] = [
        WeessSensor(coordinator, station_id, key, name, "flow") for key, name in POWER.items()
    ]
    entities.append(WeessSensor(coordinator, station_id, "battery_soc", "Batterieladestand", "flow"))
    entities.extend(
        WeessSensor(coordinator, station_id, key, name, "daily")
        for key, name in HISTORY_POINTS.items()
    )
    async_add_entities(entities)


class WeessSensor(CoordinatorEntity[WeessCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: WeessCoordinator, station_id: int, key: str, name: str, group: str
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._group = group
        self._attr_name = name + (" heute" if group == "daily" else "")
        self._attr_unique_id = f"weess_{station_id}_{group}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(station_id))},
            name=f"WEESS Station {station_id}",
            manufacturer="WEESS",
        )
        if key == "battery_soc":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif group == "flow":
            self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_suggested_display_precision = 2

    @property
    def _unit(self) -> str:
        return self.coordinator.units.get(self._key, "kWh")

    @property
    def _is_energy(self) -> bool:
        return self._group == "daily" and is_energy_unit(self._unit)

    # Daily values are reported as a running total that restarts each local day.
    # TOTAL with last_reset tolerates small corrections by the cloud, which
    # TOTAL_INCREASING would treat as a meter reset.
    @property
    def native_unit_of_measurement(self) -> str | None:
        if self._group != "daily":
            return self._attr_native_unit_of_measurement
        return UnitOfEnergy.KILO_WATT_HOUR if self._is_energy else self._unit or None

    @property
    def device_class(self) -> SensorDeviceClass | None:
        if self._group != "daily":
            return self._attr_device_class
        return SensorDeviceClass.ENERGY if self._is_energy else None

    @property
    def state_class(self) -> SensorStateClass | None:
        if self._group != "daily":
            return self._attr_state_class
        return SensorStateClass.TOTAL if self._is_energy else SensorStateClass.MEASUREMENT

    @property
    def last_reset(self) -> datetime | None:
        if not self._is_energy:
            return None
        # The day the values belong to, not the time of writing: a poll just
        # before midnight must not be booked on the next day.
        return dt_util.start_of_local_day(self.coordinator.data.get("day"))

    @property
    def native_value(self):
        value = self.coordinator.data[self._group].get(self._key)
        if isinstance(value, float) and self._group == "daily":
            return round(value, 3)
        return value
