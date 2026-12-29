"""Offline tests for the vendor-independent wire codec."""

from __future__ import annotations

import importlib.util
import struct
import unittest
from pathlib import Path


SPEC = importlib.util.spec_from_file_location(
    "weess_proto", Path(__file__).parents[1] / "custom_components/weess_cloud/proto.py"
)
proto = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(proto)


def frame(payload: bytes, flag: int = 0) -> bytes:
    return bytes([flag]) + len(payload).to_bytes(4, "big") + payload


class ProtoTest(unittest.TestCase):
    def test_grpc_web_data_and_success_trailer(self) -> None:
        data = frame(b"payload") + frame(b"grpc-status: 0\r\n", 0x80)
        self.assertEqual(proto.grpc_web_response(data), (b"payload", 0, ""))

    def test_grpc_web_error_trailer(self) -> None:
        data = frame(b"payload") + frame(
            b"grpc-status: 16\r\ngrpc-message: token expired\r\n", 0x80
        )
        self.assertEqual(proto.grpc_web_response(data), (b"payload", 16, "token expired"))

    def test_grpc_web_allows_trailer_only_error(self) -> None:
        data = frame(b"grpc-status: 16\r\n", 0x80)
        self.assertEqual(proto.grpc_web_response(data), (b"", 16, ""))

    def test_trailers_only_error_in_http_headers(self) -> None:
        headers = {"Grpc-Status": "16", "Grpc-Message": "token%20invalid"}
        self.assertEqual(proto.grpc_web_response(b"", headers), (b"", 16, "token invalid"))

    def test_empty_body_without_status_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "no data message"):
            proto.grpc_web_response(b"", {})

    def test_grpc_web_rejects_truncation(self) -> None:
        with self.assertRaisesRegex(ValueError, "truncated"):
            proto.grpc_web_response(b"\x00\x00\x00\x00\x05x")

    def test_energy_units_are_normalized(self) -> None:
        self.assertEqual(proto.energy_kwh(1500, "Wh"), 1.5)
        self.assertEqual(proto.energy_kwh(1.5, "kWh"), 1.5)
        self.assertEqual(proto.energy_kwh(0.0015, "MWh"), 1.5)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            proto.energy_kwh(1, "J")

    def test_history_decodes_packed_values_and_validity(self) -> None:
        item = (
            proto.string(1, "epvTotal")
            + proto.string(2, "kWh")
            + proto.blob(3, struct.pack("<2d", 1.25, 2.5))
            + proto.blob(4, b"\x01\x00")
        )
        message = proto.string(1, "01") + proto.string(1, "02") + proto.blob(2, item)
        decoded = proto.decode_history(message)
        self.assertEqual(decoded["times"], ["01", "02"])
        self.assertEqual(decoded["points"]["epvTotal"]["values"], [1.25, 2.5])
        self.assertEqual(decoded["points"]["epvTotal"]["valid"], [1, 0])

    def test_grid_direction_uses_links_and_positive_magnitude(self) -> None:
        grid = proto.number(3, 7) + proto.number(4, 3)
        link_from_grid = proto.number(1, 1) + proto.number(2, 3) + proto.number(3, 5)
        decoded = proto.decode_flow(proto.blob(1, grid) + proto.blob(2, link_from_grid))
        self.assertEqual(decoded["grid_import_kw"], 7.0)
        self.assertEqual(decoded["grid_export_kw"], 0.0)

    def test_flow_accepts_double_float_and_battery_direction(self) -> None:
        battery = (
            b"\x19" + struct.pack("<d", 2.5)  # field 3, double
            + b"\x15" + struct.pack("<f", 81.0)  # field 2, float32 SoC
            + proto.number(4, 2)
        )
        grid = b"\x19" + struct.pack("<d", 1.25) + proto.number(4, 3)
        to_grid = proto.number(1, 1) + proto.number(2, 4) + proto.number(3, 3)
        to_battery = proto.number(1, 1) + proto.number(2, 4) + proto.number(3, 2)
        inactive = proto.number(2, 3) + proto.number(3, 5)
        message = (
            proto.blob(1, battery) + proto.blob(1, grid)
            + proto.blob(2, to_grid) + proto.blob(2, to_battery) + proto.blob(2, inactive)
        )
        decoded = proto.decode_flow(message)
        self.assertEqual(decoded["battery_soc"], 81.0)
        self.assertEqual(decoded["battery_charge_kw"], 2.5)
        self.assertEqual(decoded["battery_discharge_kw"], 0.0)
        self.assertEqual(decoded["grid_export_kw"], 1.25)
        self.assertEqual(decoded["grid_import_kw"], 0.0)

    def test_flow_power_unit_from_node(self) -> None:
        pv = b"\x19" + struct.pack("<d", 800.0) + proto.number(4, 4) + proto.string(5, "W")
        load = b"\x19" + struct.pack("<d", 0.8) + proto.number(4, 5) + proto.string(5, "kW")
        decoded = proto.decode_flow(proto.blob(1, pv) + proto.blob(1, load))
        self.assertAlmostEqual(decoded["pv_kw"], 0.8)
        self.assertAlmostEqual(decoded["load_kw"], 0.8)

    def test_live_sample_grid_import(self) -> None:
        """Nodes and links as returned by a real station at night (Dec 2026)."""
        kw = proto.string(5, "kW")
        value = lambda v: b"\x19" + struct.pack("<d", v)  # noqa: E731 - field 3, double
        nodes = [
            proto.number(4, 1),
            proto.number(1, 1) + proto.number(2, 9) + proto.number(4, 2) + kw,
            value(0.8) + proto.number(4, 3) + kw,
            proto.number(4, 4) + kw,
            value(0.8) + proto.number(4, 5) + kw,
        ]
        links = [
            proto.number(2, 1) + proto.number(3, 2),
            proto.number(1, 1) + proto.number(2, 3) + proto.number(3, 1),
            proto.number(2, 4) + proto.number(3, 1),
            proto.number(1, 1) + proto.number(2, 1) + proto.number(3, 5),
        ]
        message = b"".join(proto.blob(1, n) for n in nodes) + b"".join(proto.blob(2, l) for l in links)
        decoded = proto.decode_flow(message)
        self.assertEqual(decoded["battery_soc"], 9)
        self.assertTrue(decoded["battery_standby"])
        self.assertAlmostEqual(decoded["grid_import_kw"], 0.8)
        self.assertEqual(decoded["grid_export_kw"], 0.0)
        self.assertAlmostEqual(decoded["load_kw"], 0.8)
        self.assertEqual(decoded["pv_kw"], 0.0)

    def test_decode_stations(self) -> None:
        station = proto.number(1, 1234) + proto.string(2, "pv.test") + proto.string(9, "Europe/Berlin")
        self.assertEqual(
            proto.decode_stations(proto.blob(1, station)),
            [{"id": 1234, "name": "pv.test", "tz": "Europe/Berlin"}],
        )

    def test_negative_varint_is_signed(self) -> None:
        self.assertEqual(proto.as_float(0, (1 << 64) - 3), -3.0)

    def test_day_index_label_formats(self) -> None:
        self.assertEqual(proto.day_index(["01", "02", "03"], 3), 2)
        self.assertEqual(proto.day_index(["2026-12-01", "2026-12-02"], 2), 1)
        self.assertEqual(proto.day_index(["1", "2"], 5), None)

    def test_series_value_respects_validity(self) -> None:
        series = {"values": [1.0, 2.0, 3.0], "valid": [1, 0, 1]}
        self.assertEqual(proto.series_value(series, 0), 1.0)
        self.assertIsNone(proto.series_value(series, 1))
        self.assertIsNone(proto.series_value(series, 5))
        self.assertEqual(proto.series_value({"values": [4.0], "valid": []}, 0), 4.0)

    def test_percent_is_not_energy(self) -> None:
        self.assertFalse(proto.is_energy_unit("%"))
        self.assertTrue(proto.is_energy_unit(" kWh "))


if __name__ == "__main__":
    unittest.main()
