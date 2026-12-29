#!/usr/bin/env python3
"""Check the WEESS Cloud API mapping outside Home Assistant (stdlib only).

Usage:
    WEESS_EMAIL=... python3 -I scripts/probe.py [YYYY-MM]

The password is read from WEESS_PASSWORD or asked for without echo. Tokens and
credentials are never printed. Output: the stations of the account, decoded EnergyFlow, the raw fields of
each flow node/link (to verify field numbers and wire types) and one month of
StationHistorical values.
"""

from __future__ import annotations

import getpass
import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "weess_cloud"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


proto = load("proto")
const = load("const")
TZ = os.environ.get("WEESS_TZ", "Europe/Berlin")


def call(service: str, method: str, payload: bytes, token: str | None = None) -> bytes:
    headers = {
        "content-type": "application/grpc-web+proto",
        "accept": "*/*",
        "x-grpc-web": "1",
        "x-custom-platform": "3",
        "x-custom-version": "v1.0.0",
        "x-custom-timezone": TZ,
        "x-custom-uuid": f"uuid-{int(time.time() * 1000)}",
        "x-custom-language": "de-de",
    }
    if token:
        headers["authorization"] = token
    request = urllib.request.Request(
        f"https://my.weess.com/{service}/{method}",
        data=proto.grpc_frame(payload),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            headers = dict(response.headers)
    except urllib.error.HTTPError as err:
        sys.exit(f"{method}: HTTP {err.code} grpc-status={err.headers.get('grpc-status')} "
                 f"grpc-message={urllib.parse.unquote(err.headers.get('grpc-message') or '')}")
    try:
        data, status, message = proto.grpc_web_response(body, headers)
    except ValueError as err:
        sys.exit(f"{method}: {err}; HTTP-Header: "
                 + ", ".join(f"{k}={v}" for k, v in headers.items()
                             if k.lower().startswith(("grpc", "content-type", "x-"))))
    if status:
        sys.exit(f"{method}: gRPC status {status} {message}")
    return data


def dump(message: dict) -> dict:
    """Field number -> list of (wire type, value) with bytes shown as hex."""
    out = {}
    for field, values in sorted(message.items()):
        out[field] = [
            (wire, value.hex() if isinstance(value, bytes) else value) for wire, value in values
        ]
    return out


def main() -> None:
    email = os.environ.get("WEESS_EMAIL") or input("E-Mail: ")
    password = os.environ.get("WEESS_PASSWORD") or getpass.getpass("Passwort: ")
    month = date.fromisoformat((sys.argv[1] if len(sys.argv) > 1 else date.today().strftime("%Y-%m")) + "-01")

    identifier = proto.number(1, 2) + proto.blob(2, proto.string(1, email))
    digest = hashlib.sha256(password.encode()).hexdigest()
    login = proto.blob(1, identifier) + proto.number(2, 1) + proto.blob(3, proto.string(1, digest))
    response = proto.fields(call(const.USER_SERVICE, "Login", login))
    access = proto.messages(response, 1)
    token = proto.text(access[0], 1) if access else ""
    if not token:
        sys.exit("Login: no access token")
    print("Login OK; response fields:", sorted(response), "access-token fields:", sorted(access[0]))

    # ListStations{type=DISTRIBUTED(1)} -> repeated Station{id=1, name=2, tz=9, type=19}
    stations = proto.messages(proto.fields(call(const.PLANT_SERVICE, "ListStations", proto.number(1, 1), token)), 1)
    print("\nAnlagen:")
    for item in stations:
        print(f"  Anlagen-ID {proto.first(item, 1)}  Name {proto.text(item, 2)!r}  tz {proto.text(item, 9)!r}")
    if not stations:
        sys.exit("Keine Anlage gefunden")
    station = int(os.environ.get("WEESS_STATION_ID") or proto.first(stations[0], 1))
    print("Verwende Anlagen-ID", station)

    flow_raw = call(const.PLANT_SERVICE, "EnergyFlow", proto.number(1, station), token)
    flow = proto.fields(flow_raw)
    print("\nEnergyFlow decoded:")
    print(json.dumps(proto.decode_flow(flow_raw), indent=2))
    print("EnergyFlow top-level fields:", sorted(flow))
    for node in proto.messages(flow, 1):
        print("  node", dump(node))
    for link in proto.messages(flow, 2):
        print("  link", dump(link))

    # EnergyElectric{id, type="day", time=YYYY-MM-DD}: what the portal shows for today.
    today = date.today().isoformat()
    electric = proto.fields(call(
        const.PLANT_SERVICE, "EnergyElectric",
        proto.number(1, station) + proto.string(2, "day") + proto.string(3, today), token))
    names = {1: "eSelfUse", 2: "eGridIn", 3: "eSelfSuff", 4: "eGridOut", 5: "production", 6: "consumption"}
    print(f"\nEnergyElectric {today}:", {n: round(proto.number_field(electric, f, 0.0), 3) for f, n in names.items()})

    duration = proto.number(1, 1) + proto.number(2, 3)
    bases = ["epv", "eload", "eselfuse", "eselfsuff", "egridin", "egridout", "eChg",
             "eDischg", "eDisChg", "edischg", "eDischarge", "eBatOut", "eBatDischg", "eBatIn"]
    for suffix in ("Total",):
        keys = [b + suffix for b in bases]
        payload = (
            proto.number(1, station)
            + proto.number(2, 3)
            + proto.blob(3, duration)
            + proto.string(4, month.strftime("%Y-%m"))
            + proto.string(5, TZ)
            + b"".join(proto.string(6, k) for k in keys)
        )
        history = proto.decode_history(
            call(const.TELEMETRY_SERVICE, "StationHistorical", payload, token)
        )
        print(f"\nStationHistorical {month:%Y-%m} *{suffix}: {len(history['times'])} labels, "
              f"first {history['times'][:2]} last {history['times'][-1:]}")
        for key in keys:
            series = history["points"].get(key)
            if not series:
                print(f"  {key:16} -- nicht geliefert")
                continue
            values = [proto.series_value(series, i) for i in range(len(history["times"]))]
            shown = [None if v is None else round(v, 2) for v in values]
            total = sum(v for v in values if v is not None)
            print(f"  {key:16} unit={series['unit']!r:6} valid={sum(1 for v in values if v is not None):2} "
                  f"sum={total:10.2f} values={shown}")


if __name__ == "__main__":
    main()
