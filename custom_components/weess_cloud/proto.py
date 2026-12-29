"""Minimal Protobuf wire codec for the observed WEESS Cloud messages.

No generated vendor code is bundled. Unknown fields are ignored.
"""

from __future__ import annotations

import struct
from collections import defaultdict
from urllib.parse import unquote


def varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative varint not supported")
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise ValueError("truncated varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if not byte & 128:
            return value, pos
    raise ValueError("varint too long")


def number(field: int, value: int) -> bytes:
    return varint(field << 3) + varint(value)


def blob(field: int, value: bytes) -> bytes:
    return varint((field << 3) | 2) + varint(len(value)) + value


def string(field: int, value: str) -> bytes:
    return blob(field, value.encode())


def fields(data: bytes) -> dict[int, list[tuple[int, object]]]:
    result = defaultdict(list)
    pos = 0
    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        field, wire = tag >> 3, tag & 7
        if not field:
            raise ValueError("invalid field")
        if wire == 0:
            value, pos = _read_varint(data, pos)
        elif wire == 1:
            if pos + 8 > len(data):
                raise ValueError("truncated double")
            value = struct.unpack_from("<d", data, pos)[0]
            pos += 8
        elif wire == 2:
            size, pos = _read_varint(data, pos)
            if pos + size > len(data):
                raise ValueError("truncated bytes")
            value = data[pos : pos + size]
            pos += size
        elif wire == 5:
            if pos + 4 > len(data):
                raise ValueError("truncated fixed32")
            value = data[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        result[field].append((wire, value))
    return result


def first(message: dict, field: int, default=None):
    values = message.get(field)
    return values[0][1] if values else default


def text(message: dict, field: int, default="") -> str:
    raw = first(message, field)
    return raw.decode() if isinstance(raw, bytes) else default


def messages(message: dict, field: int) -> list[dict]:
    return [fields(value) for wire, value in message.get(field, []) if wire == 2]


def grpc_frame(message: bytes) -> bytes:
    return b"\x00" + len(message).to_bytes(4, "big") + message


def grpc_payload(data: bytes) -> bytes:
    if len(data) < 5 or data[0] != 0:
        raise ValueError("invalid gRPC-Web frame")
    size = int.from_bytes(data[1:5], "big")
    if len(data) < size + 5:
        raise ValueError("truncated gRPC-Web frame")
    return data[5 : size + 5]


def grpc_web_response(data: bytes, headers=None) -> tuple[bytes, int, str]:
    """Return the first data message and the gRPC status.

    The status is read from the trailer frame, or from the HTTP headers for a
    "Trailers-Only" response, which servers send for errors without a body.
    """
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    payload = None
    status = int(headers["grpc-status"]) if "grpc-status" in headers else None
    message = unquote(headers.get("grpc-message", ""))
    pos = 0
    while pos < len(data):
        if pos + 5 > len(data):
            raise ValueError("truncated gRPC-Web frame header")
        flag = data[pos]
        size = int.from_bytes(data[pos + 1 : pos + 5], "big")
        end = pos + 5 + size
        if end > len(data):
            raise ValueError("truncated gRPC-Web frame")
        content = data[pos + 5 : end]
        if flag & 0x80:
            for line in content.decode("ascii", errors="replace").splitlines():
                key, separator, value = line.partition(":")
                if not separator:
                    continue
                if key.strip().lower() == "grpc-status":
                    status = int(value.strip())
                elif key.strip().lower() == "grpc-message":
                    message = unquote(value.strip())
        elif flag == 0 and payload is None:
            payload = content
        pos = end
    if payload is None and not status:
        raise ValueError("gRPC-Web response contains no data message and no status")
    return payload or b"", status or 0, message


ENERGY_FACTORS = {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0, "gwh": 1_000_000.0}


def normalize_unit(unit: str) -> str:
    return unit.strip().lower().replace("·", "").replace(" ", "")


def is_energy_unit(unit: str) -> bool:
    return normalize_unit(unit) in ENERGY_FACTORS


def energy_kwh(value: float, unit: str) -> float:
    """Convert a historical energy value to kWh."""
    normalized = normalize_unit(unit)
    if normalized not in ENERGY_FACTORS:
        raise ValueError(f"unsupported historical energy unit: {unit or '<empty>'}")
    return float(value) * ENERGY_FACTORS[normalized]


def as_float(wire: int, value) -> float:
    """Interpret a scalar field whatever wire type the server chose."""
    if wire == 1:
        return float(value)
    if wire == 5:
        return float(struct.unpack("<f", value)[0])
    if wire == 0:
        # Signed proto3 int encoded as 64-bit two's complement.
        return float(value - (1 << 64) if value >= 1 << 63 else value)
    raise ValueError(f"field is not numeric (wire type {wire})")


def number_field(message: dict, field: int, default=None):
    values = message.get(field)
    return as_float(*values[0]) if values else default


NODE_KINDS = {2: "battery", 3: "grid", 4: "pv", 5: "load"}
POWER_FACTORS = {"w": 0.001, "kw": 1.0, "mw": 1000.0}


def power_kw(value: float, unit: str) -> float:
    """Convert a node value to kW; the portal reports 'kW', an empty unit means kW."""
    normalized = normalize_unit(unit) or "kw"
    if normalized not in POWER_FACTORS:
        raise ValueError(f"unsupported power unit: {unit}")
    return float(value) * POWER_FACTORS[normalized]


def decode_flow(message: bytes) -> dict[str, float | int | bool | None]:
    """Decode EnergyFlowResponse{nodes=1, links=2} (power in kW, SoC in %).

    Node: stand_by=1, soc=2 (int64), value=3 (double), type=4, unit=5.
    Link: is_flow=1, from=2, to=3. Types: 1 inverter, 2 battery, 3 grid, 4 PV, 5 load.

    Node values are magnitudes; the direction comes from the active links
    (field 2 = source kind, field 3 = target kind).
    """
    response = fields(message)
    result: dict[str, float | int | bool | None] = {}
    for node in messages(response, 1):
        kind = NODE_KINDS.get(first(node, 4))
        if not kind:
            continue
        result[f"{kind}_kw"] = power_kw(number_field(node, 3, 0.0), text(node, 5))
        if kind == "battery":
            soc = number_field(node, 2)
            result["battery_soc"] = round(soc, 1) if soc is not None else None
            result["battery_standby"] = bool(first(node, 1, 0))
    grid = abs(result.get("grid_kw", 0.0))
    battery = abs(result.get("battery_kw", 0.0))
    result.update(
        grid_import_kw=0.0,
        grid_export_kw=0.0,
        battery_charge_kw=0.0,
        battery_discharge_kw=0.0,
    )
    for link in messages(response, 2):
        if not first(link, 1, 0):
            continue
        source, target = first(link, 2), first(link, 3)
        if source == 3:
            result["grid_import_kw"] = grid
        elif target == 3:
            result["grid_export_kw"] = grid
        if source == 2:
            result["battery_discharge_kw"] = battery
        elif target == 2:
            result["battery_charge_kw"] = battery
    return result


def decode_history(message: bytes) -> dict:
    """Decode StationHistorical into parallel times and point arrays."""
    response = fields(message)
    times = [value.decode() for wire, value in response.get(1, []) if wire == 2]
    points = {}
    for item in messages(response, 2):
        key = text(item, 1)
        values: list[float] = []
        for wire, value in item.get(3, []):
            if wire == 2:
                if len(value) % 8:
                    raise ValueError("invalid packed double array")
                values.extend(struct.unpack(f"<{len(value) // 8}d", value))
            else:
                values.append(as_float(wire, value))
        valid: list[int] = []
        for wire, value in item.get(4, []):
            if wire == 0:
                valid.append(value)
            elif wire == 2:
                pos = 0
                while pos < len(value):
                    flag, pos = _read_varint(value, pos)
                    valid.append(flag)
        points[key] = {"unit": text(item, 2), "values": values, "valid": valid}
    return {"times": times, "points": points}


def decode_stations(message: bytes) -> list[dict]:
    """Decode ListStationsResponse{stations=1: Station{id=1, name=2, tz=9}}."""
    return [
        {"id": first(item, 1), "name": text(item, 2), "tz": text(item, 9)}
        for item in messages(fields(message), 1)
        if first(item, 1)
    ]


def day_index(times: list[str], day: int) -> int | None:
    """Find the index of a day of month in labels like '05', '5' or '2026-12-05'."""
    for index, label in enumerate(times):
        tail = label.strip().split("-")[-1].split(" ")[0]
        if tail.isdigit() and int(tail) == day:
            return index
    return None


def series_value(series: dict, index: int) -> float | None:
    """Return the value at index if it exists and is flagged valid."""
    values, valid = series["values"], series["valid"]
    if index >= len(values):
        return None
    # An absent validity array means all values are valid.
    if valid and (index >= len(valid) or not valid[index]):
        return None
    return values[index]
