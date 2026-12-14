"""Tests for daily profiles (simulator.profile) and cyclic "onChange" messages."""

import json
import logging
from pathlib import Path

import pytest

from main import _build_cyclic_task, load_devices
from simulator.cyclic import CyclicMessage, CyclicTask
from simulator.datastore import DatapointStore
from simulator.profile import Profile, ProfileField
from simulator.protocol.collect import segment_collect
from simulator.protocol.encoders import RawEncoder
from simulator.protocol.uds import UDSHandler

ROOT = Path(__file__).resolve().parent.parent

VALUES = "100 AABBCCDDEE\n200 01020304\n300 7F\n"


class FakeBus:
    """Collects sent frames; offers just what devices and tasks need."""

    def __init__(self):
        self.sent = []

    def register_rx(self, arb_id, callback):
        pass

    async def send(self, arb_id, data):
        self.sent.append((arb_id, bytes(data)))


class FakeClock:
    def __init__(self, seconds=0):
        self.seconds = seconds

    def __call__(self):
        return self.seconds


def hms(h, m=0, s=0):
    return h * 3600 + m * 60 + s


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "dp.txt"
    path.write_text(VALUES)
    return DatapointStore.from_file(path)


@pytest.fixture
def make_profile(tmp_path, store):
    """Build a profile from CSV text and attach it to the store."""
    def _make(text, fields, clock=None):
        (tmp_path / "p.csv").write_text(text, encoding="utf-8")
        clock = clock or FakeClock()
        profile = Profile.from_config(
            "dev", {"file": "p.csv", "fields": fields}, tmp_path, store, clock
        )
        profile.attach(store)
        return clock
    return _make


def field(col="a", offset=0, length=2, **kwargs):
    return {"col": col, "offset": offset, "len": length, **kwargs}


# ------------------------------------------------------------------
# Field encoding
# ------------------------------------------------------------------

@pytest.mark.parametrize("length,signed,value,expected", [
    (1, False, 200, "c8"),
    (1, True, -2, "fe"),
    (2, False, 2259, "d308"),
    (2, True, -110, "92ff"),
    (4, True, 739, "e3020000"),
    (4, True, -5932, "d4e8ffff"),
    (4, False, 4294967295, "ffffffff"),
])
def test_encode(length, signed, value, expected):
    assert ProfileField("a", 0, length, signed).encode(value) == (bytes.fromhex(expected), False)


@pytest.mark.parametrize("length,signed,value,expected", [
    (1, False, 256, "ff"),
    (1, False, -1, "00"),
    (1, True, 128, "7f"),
    (2, True, 40000, "ff7f"),
    (2, True, -40000, "0080"),
    (4, True, 1e12, "ffffff7f"),
])
def test_encode_clamps(length, signed, value, expected):
    assert ProfileField("a", 0, length, signed).encode(value) == (bytes.fromhex(expected), True)


def test_encode_scale():
    assert ProfileField("a", 0, 2, True, 0.1).encode(21.5)[0] == (215).to_bytes(2, "little")


def test_out_of_range_warns_once(make_profile, store, caplog):
    with caplog.at_level(logging.WARNING, logger="simulator.profile"):
        make_profile("t,a\n00:00,70000\n01:00,80000\n", {"200": [field()]})
    assert len(caplog.records) == 1
    assert store.read(200) == bytes.fromhex("ffff0304")


def test_other_bytes_unchanged_and_column_used_twice(make_profile, store):
    make_profile("t,a\n00:00:00,258\n", {"100": [field(offset=0), field(offset=3)]})
    assert store.read(100) == bytes.fromhex("0201CC0201")
    assert store.read(200) == bytes.fromhex("01020304")  # not in the profile


# ------------------------------------------------------------------
# Row selection
# ------------------------------------------------------------------

def test_row_follows_time_of_day(make_profile, store):
    clock = make_profile(
        "t,a\n00:00:00,1\n00:00:10,2\n23:59:50,3\n", {"300": [field(length=1)]}
    )
    for now, expected in [
        (0, 1), (9.9, 1), (10, 2), (hms(23, 59, 49), 2), (hms(23, 59, 50), 3),
        (hms(23, 59, 59), 3), (0, 1),  # midnight: start again
    ]:
        clock.seconds = now
        assert store.read(300) == bytes([expected]), now


def test_before_first_row_uses_last_row(make_profile, store):
    clock = make_profile("t,a\n06:00,1\n22:00,2\n", {"300": [field(length=1)]})
    clock.seconds = hms(5, 59, 59)
    assert store.read(300) == b"\x02"
    clock.seconds = hms(6)
    assert store.read(300) == b"\x01"


# ------------------------------------------------------------------
# File format and configuration errors
# ------------------------------------------------------------------

def test_file_tolerates_bom_crlf_blank_lines_and_other_columns(make_profile, store):
    make_profile("﻿t,x.y,a\r\n00:00:00,text,5\r\n\r\n", {"300": [field(length=1)]})
    assert store.read(300) == b"\x05"


@pytest.mark.parametrize("text,message", [
    ("", "not found"),
    ("t,b\n00:00,1\n", "'a' not found"),
    ("t,a,a\n00:00,1,2\n", "not unique"),
    ("t,a\n", "no rows"),
    ("t,a\n00:00,x\n", "not a number"),
    ("t,a\n00:00,nan\n", "not a number"),
    ("t,a\n00:00,1,2\n", "expected 2 cells"),
    ("t,a\n24:00,1\n", "invalid time"),
    ("t,a\n0:61,1\n", "invalid time"),
    ("t,a\nnoon,1\n", "invalid time"),
    ("t,a\n01:00,1\n01:00,2\n", "not ascending"),
])
def test_invalid_file(make_profile, text, message):
    with pytest.raises(ValueError, match=message):
        make_profile(text, {"300": [field(length=1)]})


@pytest.mark.parametrize("fields,message", [
    ({}, "non-empty"),
    ({"x": [field()]}, "invalid DID"),
    ({"999": [field()]}, "DID 999 not found"),
    ({"200": []}, "non-empty list"),
    ({"200": [field(offset=3)]}, "exceeds the datapoint length"),
    ({"200": [field(), field(offset=1)]}, "overlaps"),
    ({"200": [field(length=3)]}, "'len'"),
    ({"200": [field(offset=-1)]}, "'offset'"),
    ({"200": [field(scale=0)]}, "'scale'"),
    ({"200": [field(signed="yes")]}, "'signed'"),
    ({"200": [field(sined=True)]}, "unknown key"),
    ({"200": [{"col": "a", "offset": 0}]}, "missing key 'len'"),
])
def test_invalid_fields(make_profile, fields, message):
    with pytest.raises(ValueError, match=message):
        make_profile("t,a\n00:00,1\n", fields)


# ------------------------------------------------------------------
# UDS and collect
# ------------------------------------------------------------------

def collect_task(store, *messages):
    bus = FakeBus()
    return CyclicTask("dev", 0x451, list(messages), bus, store), bus


def raw_message(did, on_change=False):
    return CyclicMessage(did, 1.0, RawEncoder({"val": ""}), on_change)


async def test_uds_and_collect_deliver_same_value(make_profile, store):
    clock = make_profile("t,a\n00:00,1\n12:00,-2\n", {"200": [field(signed=True)]})
    msg = raw_message(200)
    task, bus = collect_task(store, msg)
    for now, value in [(0, "01000304"), (hms(12), "feff0304")]:
        clock.seconds = now
        bus.sent.clear()
        await task._send(msg)
        expected = bytes.fromhex(value)
        assert bus.sent == [(0x451, f) for f in segment_collect(200, expected)]
        assert UDSHandler().handle(b"\x22\x00\xC8", store) == b"\x62\x00\xC8" + expected


def test_write_is_accepted_but_profile_wins(make_profile, store):
    make_profile("t,a\n00:00,5\n", {"300": [field(length=1)]})
    handler = UDSHandler()
    assert handler.handle(b"\x2E\x01\x2C\x63", store) == b"\x6E\x01\x2C"
    assert handler.handle(b"\x22\x01\x2C", store) == b"\x62\x01\x2C\x05"


async def test_on_change(make_profile, store):
    clock = make_profile("t,a\n00:00,1\n01:00,1\n02:00,2\n", {"300": [field(length=1)]})
    msg = raw_message(300, on_change=True)
    task, bus = collect_task(store, msg)
    counts = []
    for hour in (0, 0, 1, 2, 2):
        clock.seconds = hms(hour)
        await task._send(msg)
        counts.append(len(bus.sent))
    assert counts == [1, 1, 1, 2, 2]


async def test_without_on_change_every_tick_is_sent(store):
    msg = raw_message(300)
    task, bus = collect_task(store, msg)
    for _ in range(3):
        await task._send(msg)
    assert len(bus.sent) == 3


@pytest.mark.parametrize("on_change", [False, True])
async def test_empty_cell_stops_collect_but_not_uds(make_profile, store, on_change):
    clock = make_profile("t,a\n00:00,7\n01:00,\n02:00,7\n", {"300": [field(length=1)]})
    msg = raw_message(300, on_change)
    task, bus = collect_task(store, msg)
    counts = []
    for hour in (0, 1, 1, 2):
        clock.seconds = hms(hour)
        await task._send(msg)
        counts.append(len(bus.sent))
        assert UDSHandler().handle(b"\x22\x01\x2C", store) == b"\x62\x01\x2C\x07"
    assert counts == [1, 1, 1, 2]  # sent again after the gap, although unchanged


def test_empty_cell_at_start_of_day_continues_previous_day(make_profile, store):
    make_profile("t,a\n00:00,\n01:00,1\n02:00,2\n", {"300": [field(length=1)]})
    assert not store.broadcast_enabled(300)
    assert store.read(300) == b"\x02"


def test_empty_column_keeps_virtdata_value(make_profile, store, caplog):
    with caplog.at_level(logging.WARNING, logger="simulator.profile"):
        make_profile("t,a\n00:00,\n", {"300": [field(length=1)]})
    assert "is empty" in caplog.text
    assert store.read(300) == b"\x7F"
    assert not store.broadcast_enabled(300)


# ------------------------------------------------------------------
# devices.json
# ------------------------------------------------------------------

def test_on_change_config(store):
    def build(**extra):
        entry = {"did": 300, "schedule": 1, "encoder": {"fct": "raw"}, **extra}
        return _build_cyclic_task(
            "dev", {"tx": "0x451", "messages": [entry]}, FakeBus(), store
        )._messages[0].on_change

    assert build() is False
    assert build(onChange=True) is True
    with pytest.raises(ValueError, match="onChange"):
        build(onChange="yes")


def test_example_config(caplog):
    with caplog.at_level(logging.WARNING):
        devices = load_devices(ROOT / "config" / "devices_profile.json", FakeBus(), 0, 0.0)
    assert not caplog.records
    vx3 = next(d for d in devices if d.name == "vx3")
    pv = vx3.datastore.read(1690)
    assert len(pv) == 17 and pv[0:2] == pv[12:14] and pv[16] == 2


def test_config_error_names_device(tmp_path):
    (tmp_path / "virtdata_1.txt").write_text(VALUES)
    (tmp_path / "p.csv").write_text("t,b\n00:00,1\n")
    cfg = {"dev1": {
        "tx": "0x680", "dpList": "Open3Edatapoints_1.py",
        "profile": {"file": "p.csv", "fields": {"300": [field(length=1)]}},
    }}
    (tmp_path / "devices.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match=r"\[dev1\] profile: .*'a' not found"):
        load_devices(tmp_path / "devices.json", FakeBus(), 0, 0.0)
