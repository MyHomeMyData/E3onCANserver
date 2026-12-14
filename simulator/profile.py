"""
profile.py – Datapoint values that follow a daily profile (CSV file).

A profile describes how selected datapoints change over one day.  The first
column of the CSV file is the local time of day, every other column holds
physical values::

    time,1603.ActivePower,1836
    00:00:00,480,0
    06:30:00,1250,-900

The row for the current local time is the last one whose time is not later
than now (no interpolation).  Before the first row of the day the last row
applies, i.e. the profile repeats every day.

Where a value goes inside the datapoint is described by the ``"profile"``
block of a device in devices.json, not derived from the open3e codecs.  Each
field is written little-endian into the bytes from the virtdata file; all
other bytes keep their virtdata value.

The simulator knows nothing about the meaning of the values.  Keeping them
consistent with each other is the job of the tool that creates the profile.

Empty cells
-----------
An empty cell means that the device does not broadcast the DID (collect
protocol) during that time.  UDS reads are still answered, as on a real
device, with the last value that was present in the profile.

All payloads are encoded once when the profile is loaded, so configuration
errors show up at startup and not in the middle of the day.
"""

from __future__ import annotations

import csv
import logging
import math
import time
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from simulator.datastore import DatapointStore

logger = logging.getLogger(__name__)

# Returns the current local time as seconds since midnight.
Clock = Callable[[], float]

_FIELD_KEYS = frozenset({"col", "offset", "len", "signed", "scale"})
_FIELD_LENGTHS = (1, 2, 4)


def local_seconds_of_day() -> float:
    """Return the current local wall-clock time as seconds since midnight."""
    t = time.localtime()
    return t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class ProfileField:
    """
    Position and type of one profile column inside a datapoint.

    Attributes
    ----------
    col :
        Name of the CSV column.
    offset :
        Position of the first byte within the datapoint.
    length :
        Number of bytes (1, 2 or 4), little-endian.
    signed :
        True for two's complement integers.
    scale :
        Physical value of one raw step: raw = round(value / scale).
    """
    col: str
    offset: int
    length: int
    signed: bool = False
    scale: float = 1.0

    @classmethod
    def from_config(cls, raw: Any) -> "ProfileField":
        """Create a field from its devices.json entry (ValueError if malformed)."""
        if not isinstance(raw, dict):
            raise ValueError(f"field must be an object, got {raw!r}")
        unknown = sorted(set(raw) - _FIELD_KEYS)
        if unknown:
            raise ValueError(f"unknown key(s) {unknown} in field {raw!r}")
        for key in ("col", "offset", "len"):
            if key not in raw:
                raise ValueError(f"missing key '{key}' in field {raw!r}")

        if not isinstance(raw["col"], str):
            raise ValueError(f"'col' must be a string in field {raw!r}")
        if not _is_int(raw["offset"]) or raw["offset"] < 0:
            raise ValueError(f"'offset' must be an integer >= 0 in field {raw!r}")
        if not _is_int(raw["len"]) or raw["len"] not in _FIELD_LENGTHS:
            raise ValueError(f"'len' must be one of {_FIELD_LENGTHS} in field {raw!r}")
        signed = raw.get("signed", False)
        if not isinstance(signed, bool):
            raise ValueError(f"'signed' must be true or false in field {raw!r}")
        scale = raw.get("scale", 1)
        if (
            isinstance(scale, bool) or not isinstance(scale, (int, float))
            or not math.isfinite(scale) or scale <= 0
        ):
            raise ValueError(f"'scale' must be a number > 0 in field {raw!r}")
        return cls(raw["col"], raw["offset"], raw["len"], signed, scale)

    def encode(self, value: float) -> tuple[bytes, bool]:
        """
        Encode a physical value.

        Returns
        -------
        (data, clamped)
            data    – the encoded bytes.
            clamped – True if the value was limited to the range of the type.
        """
        bits = 8 * self.length
        low, high = (-(1 << bits - 1), (1 << bits - 1) - 1) if self.signed \
            else (0, (1 << bits) - 1)
        raw = round(value / self.scale)
        limited = min(max(raw, low), high)
        return limited.to_bytes(self.length, "little", signed=self.signed), limited != raw


def _parse_time(text: str) -> int:
    """Parse ``HH:MM`` or ``HH:MM:SS`` into seconds since midnight."""
    parts = text.strip().split(":")
    if len(parts) not in (2, 3) or not all(p.isascii() and p.isdigit() for p in parts):
        raise ValueError(f"invalid time {text!r}, expected HH:MM:SS")
    hours, minutes, seconds = (int(p) for p in (parts + ["0"])[:3])
    if hours > 23 or minutes > 59 or seconds > 59:
        raise ValueError(f"invalid time {text!r}, expected 00:00:00 to 23:59:59")
    return hours * 3600 + minutes * 60 + seconds


def _read_columns(
    path: Path, wanted: List[str]
) -> tuple[List[int], Dict[str, List[Optional[float]]]]:
    """
    Read the time column and the *wanted* value columns of a profile file.

    Other columns are ignored, they may hold data for other tools.  Empty
    cells are returned as None.
    """
    times: List[int] = []
    columns: Dict[str, List[Optional[float]]] = {name: [] for name in wanted}

    # utf-8-sig: tolerate the byte order mark written by spreadsheet programs
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = [name.strip() for name in next(reader, [])]
        index: Dict[str, int] = {}
        for name in columns:
            count = header[1:].count(name)
            if count != 1:
                problem = "not found" if count == 0 else "not unique"
                raise ValueError(f"{path}: column {name!r} {problem}")
            index[name] = header.index(name, 1)

        for row in reader:
            if not row:
                continue  # blank line
            where = f"{path}:{reader.line_num}"
            if len(row) != len(header):
                raise ValueError(
                    f"{where}: expected {len(header)} cells, got {len(row)}"
                )
            try:
                seconds = _parse_time(row[0])
            except ValueError as exc:
                raise ValueError(f"{where}: {exc}") from exc
            if times and seconds <= times[-1]:
                raise ValueError(f"{where}: time {row[0]!r} is not ascending")
            times.append(seconds)

            for name, idx in index.items():
                cell = row[idx].strip()
                if not cell:
                    columns[name].append(None)
                    continue
                try:
                    value = float(cell)
                except ValueError:
                    value = math.nan
                if not math.isfinite(value):
                    raise ValueError(
                        f"{where}: column {name!r}: {cell!r} is not a number"
                    )
                columns[name].append(value)

    if not times:
        raise ValueError(f"{path}: profile has no rows")
    return times, columns


class Profile:
    """
    Daily profile for the datapoints of one device.

    Parameters
    ----------
    device_name :
        Used in log messages.
    path :
        Profile file (CSV).
    fields :
        Mapping DID → list of ProfileField.
    store :
        DatapointStore of the device.  Provides the bytes not covered by a
        field; read once at construction.
    clock :
        Returns the local time as seconds since midnight.  Replaceable for
        tests.

    Raises
    ------
    ValueError
        If the file or the fields are invalid (unknown DID or column, field
        beyond the end of the datapoint, cell that is not a number, ...).
    """

    def __init__(
        self,
        device_name: str,
        path: Path,
        fields: Dict[int, List[ProfileField]],
        store: DatapointStore,
        clock: Clock = local_seconds_of_day,
    ) -> None:
        self._clock = clock
        self._payloads: Dict[int, List[bytes]] = {}
        self._present: Dict[int, List[bool]] = {}

        templates = {did: self._template(did, flds, store) for did, flds in fields.items()}
        self._times, columns = _read_columns(
            path, sorted({f.col for flds in fields.values() for f in flds})
        )

        for name, values in columns.items():
            if all(v is None for v in values):
                logger.warning(
                    "[%s] profile column %r is empty, using the virtdata value",
                    device_name, name,
                )
        for did, flds in fields.items():
            self._encode_did(device_name, did, flds, templates[did], columns)

        logger.info(
            "[%s] loaded profile %s: %d rows, DIDs %s",
            device_name, path, len(self._times), sorted(fields),
        )

    @classmethod
    def from_config(
        cls,
        device_name: str,
        cfg: Any,
        base_dir: Path,
        store: DatapointStore,
        clock: Clock = local_seconds_of_day,
    ) -> "Profile":
        """
        Create a Profile from the ``"profile"`` block of a device.

        ``file`` is resolved relative to *base_dir* (the folder of the
        devices JSON file).
        """
        try:
            if not isinstance(cfg, dict) or set(cfg) != {"file", "fields"}:
                raise ValueError("expected an object with 'file' and 'fields'")
            if not isinstance(cfg["file"], str):
                raise ValueError("'file' must be a string")
            if not isinstance(cfg["fields"], dict) or not cfg["fields"]:
                raise ValueError("'fields' must be a non-empty object")

            fields: Dict[int, List[ProfileField]] = {}
            for key, raw_fields in cfg["fields"].items():
                if not (key.isascii() and key.isdigit()):
                    raise ValueError(f"invalid DID {key!r} in 'fields'")
                if not isinstance(raw_fields, list) or not raw_fields:
                    raise ValueError(f"DID {key}: expected a non-empty list of fields")
                try:
                    fields[int(key)] = [ProfileField.from_config(f) for f in raw_fields]
                except ValueError as exc:
                    raise ValueError(f"DID {key}: {exc}") from exc
            return cls(device_name, base_dir / cfg["file"], fields, store, clock)
        except ValueError as exc:
            raise ValueError(f"[{device_name}] profile: {exc}") from exc

    # ------------------------------------------------------------------
    # Access
    # ------------------------------------------------------------------

    def value(self, did: int) -> bytes:
        """Return the datapoint bytes of *did* for the current time."""
        return self._payloads[did][self._row()]

    def is_present(self, did: int) -> bool:
        """Return False while a cell of *did* is empty (no broadcast)."""
        return self._present[did][self._row()]

    def attach(self, store: DatapointStore) -> None:
        """Let *store* return the profile values for all DIDs of the profile."""
        for did in self._payloads:
            store.register_resolver(did, lambda did=did: self.value(did))
            store.register_broadcast_gate(did, lambda did=did: self.is_present(did))

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _row(self) -> int:
        # -1 (before the first row) selects the last row of the day
        return bisect_right(self._times, self._clock()) - 1

    @staticmethod
    def _template(
        did: int, fields: List[ProfileField], store: DatapointStore
    ) -> bytes:
        """Return the virtdata bytes of *did* after checking the field layout."""
        template = store.read(did)
        if template is None:
            raise ValueError(f"DID {did} not found in the datapoint values file")
        used: set[int] = set()
        for field in fields:
            span = set(range(field.offset, field.offset + field.length))
            if max(span) >= len(template):
                raise ValueError(
                    f"DID {did}: field {field.col!r} (offset {field.offset},"
                    f" len {field.length}) exceeds the datapoint length"
                    f" of {len(template)} bytes"
                )
            if used & span:
                raise ValueError(f"DID {did}: field {field.col!r} overlaps another field")
            used |= span
        return template

    def _encode_did(
        self,
        device_name: str,
        did: int,
        fields: List[ProfileField],
        template: bytes,
        columns: Dict[str, List[Optional[float]]],
    ) -> None:
        rows = range(len(self._times))
        payloads = [bytearray(template) for _ in rows]
        present = [True for _ in rows]

        for field in fields:
            values = columns[field.col]
            # Empty cells keep the last value.  The profile repeats daily, so
            # gaps at the start of the day continue the end of the day.
            last = next((v for v in reversed(values) if v is not None), None)
            warned = False
            for i in rows:
                if values[i] is None:
                    present[i] = False
                else:
                    last = values[i]
                if last is None:
                    continue  # column without any value: keep virtdata bytes
                data, clamped = field.encode(last)
                payloads[i][field.offset:field.offset + field.length] = data
                if clamped and not warned:
                    warned = True
                    logger.warning(
                        "[%s] profile: DID %d, column %r: value %s is out of range"
                        " and was limited (further values not reported)",
                        device_name, did, field.col, last,
                    )

        self._payloads[did] = [bytes(p) for p in payloads]
        self._present[did] = present
