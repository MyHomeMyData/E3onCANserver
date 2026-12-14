![Logo](admin/e3oncan_small.png)
# E3onCANserver

A simulator of Viessmann E3-series devices (Vitocal, Vitodens, VX3/Vitocharge) on CAN-bus and via DoIP.

The simulator listens on a virtual CAN interface (`vcan0`) and responds to
**UDSonCAN** requests from client software such as
[open3e](https://github.com/open3e/open3e) or [ioBroker.e3oncan](https://github.com/MyHomeMyData/ioBroker.e3oncan).  Multiple devices can be simulated
in parallel, each on its own CAN arbitration ID.

Alternatively, the DoIP (Diagnostics over IP, ISO 13400) protocol can be used over TCP/IP. Only one connection is served at a time; all devices are reachable through it. The CAN bus is then deactivated.

## Status

**v0.9.0 – DoIP server serves one connection at a time, like a real device**

| Feature | Status |
|---|---|
| UDS ReadDataByIdentifier (0x22) | ✅ |
| UDS WriteDataByIdentifier (0x2E) | ✅ |
| ISO-TP Single Frame | ✅ |
| ISO-TP Multi-Frame (FF/CF/FC) | ✅ |
| Multiple parallel devices | ✅ |
| Dynamic value generation (daily profiles) | ✅ |
| Cyclic unsolicited TX (Collect protocol) | ✅ |
| Energy meter simulation (E380 CA, E3100CB) | ✅ |
| Inter-frame delay | ✅ |
| Fault injection for robustness testing | ✅ |
| Viessmann Service 77 write protocol | ✅ |
| DIDs with variable data length | ✅ |
| DoIP (ISO 13400) server | ✅ |
| Docker files | ✅ |

## Requirements

- Python ≥ 3.10
- Linux with `vcan` kernel module (for real operation)
- [python-can](https://python-can.readthedocs.io/) ≥ 4.3

```bash
pip install -r requirements.txt
```

## Setting up vcan0

```bash
sudo modprobe vcan
sudo ip link add dev vcan0 type vcan
sudo ip link set up vcan0
```

## Configuration

### Devices file (JSON)

Pass the path via `--devices`.  Full example (`config/devices.json`):

```json
{
  "vcal": {
    "tx": "0x680",
    "dpList": "../data/Open3Edatapoints_680.py",
    "prop": "HPMUMASTER",
    "delay": 20,
    "errors": 5.0,
    "service77": [1100, 1101],
    "cyclic": {
      "tx": "0x693",
      "messages": [
        { "did": 256,
          "schedule": 17,
          "encoder": { "fct": "raw", "_args": { "val": "" } }
        },
        { "did": 506,
          "schedule": 1,
          "encoder": { "fct": "localtime", "_args": { "format": "hhmmss" } }
        },
        { "did": 954,
          "schedule": 13,
          "encoder": { "fct": "raw", "_args": { "val": "" } }
        }
      ]
    }
  },
  "vx3": {
    "tx": "0x6a1",
    "dpList": "../data/Open3Edatapoints_6a1.py",
    "prop": "EMCUMASTER",
    "cyclic": {
      "tx": "0x451",
      "messages": [
        { "did": 506,
          "schedule": 1,
          "encoder": { "fct": "localtime", "_args": { "format": "hhmmss" } }
        }
      ]
    }
  },
  "energy_meter": {
    "e380ca_97": { "tx": "0x250", "msg": "00 00 00 00 00 00 00 00", "schedule": 1 },
    "e380ca_98": { "tx": "0x251", "msg": "00 00 00 00 00 00 00 00", "schedule": 1 },
    "e3100cb":   { "tx": "0x569", "msg": "00 00 00 04 00 00 00 00", "schedule": 1 }
  }
}
```

| Key | Description |
|---|---|
| `tx` | CAN ID on which the **client** sends requests (hex string) |
| `dpList` | Datapoint list file – path relative to the devices JSON file and to the datapoint values file (`virtdata_xxx.txt`) |
| `prop` | Device property string (informational) |
| `delay` | Inter-frame delay in ms for UDS responses (0–200, optional). Overrides `--delay`. |
| `errors` | Fault injection rate in % for UDS responses (0.0–20.0, optional). Overrides `--errors`. |
| `service77` | List of DID integers protected against normal WriteDataByIdentifier (optional). These DIDs can only be written via Service 77. |
| `variableLengthDids` | List of `[DID, max_len]` pairs for DIDs whose data length may change on WriteDataByIdentifier (optional, see [Variable data length](#variable-data-length)). |
| `profile` | Values that change over the day, read from a CSV file (optional, see [Daily profiles](#daily-profiles)). |
| `cyclic` | Specification of unsolicited, cyclically sent messages (optional, see [Collect](#collect-cyclic-unsolicited-tx)) |
| `energy_meter` | Optional section. Each entry sends a fixed raw CAN frame at a fixed interval (see below). |

The simulator responds on `tx + 0x10` (e.g. requests on `0x680` → responses on `0x690`).

### Variable data length

Real devices return text datapoints (codec `O3EUtf8`) in two ways:

| Behaviour | Device (observed) | Example DID 627 |
|---|---|---|
| Fixed length | Vitocal (heat pump) | Always 40 bytes: name padded with `00`. "HK1" → `484b3100…00` (40 bytes), also after renaming. |
| Variable length | Vitodens | Name plus exactly one `00`. "HK1" → `484b3100` (4 bytes), "HK11" → `484b313100` (5 bytes). |

By default every DID has a **fixed length**: a WriteDataByIdentifier (0x2E) is accepted only with exactly the stored length, any other length is answered with NRC `0x13` (incorrectMessageLengthOrInvalidFormat).

DIDs listed under `variableLengthDids` have a **variable length**. Each entry is a pair `[DID, max_len]`: a write of any length from 1 up to `max_len` is accepted. The value is stored with exactly the written length, and subsequent reads return it with that length. A longer write is answered with NRC `0x13` and the value stays unchanged. The entry in the values file may be shorter than `max_len`. The list applies per DID, independent of the codec.

```json
"vdens": {
  "tx": "0x680",
  "dpList": "../data/Open3Edatapoints_vdens_680.py",
  "prop": "HMUMASTER",
  "variableLengthDids": [
    [627, 40], [628, 40], [629, 40], [630, 40],
    [631, 40], [632, 40], [633, 40], [634, 40]
  ]
}
```

The `max_len` of 40 bytes for all heating circuit names matches the behaviour of a real Vitodens (note that `Open3Edatapoints.py` defines only 12 bytes for 631–634).

A ready-made example is `config/devices_vdens.json` with values in `data/virtdata_vdens_680.txt` (627 = "HK1", 4 bytes; 628 = "Heizkreis 2", 12 bytes).

* A malformed entry (not a `[DID, max_len]` pair of integers, or `max_len` < 1) stops the simulator at startup with an error.
* A DID that is missing in the values file, or whose stored value is longer than `max_len`, is logged as a warning.

Notes:
* The Service 77 protection list (NRC `0x22`) takes precedence over the length check.
* Service 77 writes are not length-checked.
* Changed values are kept in memory only and are lost when the simulator restarts.
* It is not verified that real devices answer an invalid write length with NRC `0x13`; the simulator assumes it.

### Daily profiles

By default a datapoint keeps the value from the values file. With a `profile` block, selected DIDs follow a CSV file with values over one day. UDS reads and collect messages return the same value.

```csv
time,grid.power,pv.power
00:00:00,350,0
12:00:00,-2100,3939
18:30:00,1562,0
```

* The first column is the **local time of day** (`HH:MM:SS` or `HH:MM`, ascending, any step width). Its name does not matter.
* The last row whose time has been reached applies; values are not interpolated. The profile repeats every day: before the first row, the last row of the file applies.
* Columns that are not used in `fields` are ignored.
* An **empty cell** means that the DID is not broadcast via collect during that time. UDS reads are still answered, with the last value present in the profile.

The `fields` block defines where the values go within each datapoint:

```json
"vx3": {
  "tx": "0x6a1",
  "dpList": "../data/Open3Edatapoints_6a1.py",
  "profile": {
    "file": "../data/profile_example.csv",
    "fields": {
      "1603": [ { "col": "grid.power", "offset": 0, "len": 2, "signed": true, "scale": 1 } ],
      "1690": [ { "col": "pv.power", "offset": 0,  "len": 2, "signed": true, "scale": 1 },
                { "col": "pv.power", "offset": 12, "len": 2, "signed": true, "scale": 1 } ]
    }
  }
}
```

| Key | Description |
|---|---|
| `file` | Profile file, path relative to the devices JSON file |
| `col` | Column name. A column may be used by several fields. |
| `offset` | Position of the first byte within the datapoint |
| `len` | Number of bytes: 1, 2 or 4 (little-endian) |
| `signed` | `true` for signed values (optional, default `false`) |
| `scale` | Raw value = round(value / `scale`) (optional, default 1) |

All other bytes of the datapoint keep the value from the values file. A value outside the range of its type is limited and logged as a warning once per field.

Notes:
* Errors in the profile stop the simulator at startup, e.g. a missing column or DID, a field beyond the end of the datapoint, or a cell that is not a number.
* A write to a profile DID is checked and answered as usual, but reads keep returning the profile value.
* In Docker, set the time zone with `TZ` (see [Environment variables](#environment-variables)), otherwise the profile follows UTC.

A ready-made example is `config/devices_profile.json` with the artificial profile `data/profile_example.csv`.

### Datapoint list file (Python)

Not implemented yet.

### Datapoint values file

Corresponding to each datapoint list file a values file must exist in the same folder. It contains the byte-coded values for datapoints.

One datapoint per line: decimal DID, space, hex bytes.
Lines starting with `#` are comments.

```
# DID  value (hex bytes)
256 01021f091400fd010109c000020064026500040037343730363238323033333037313238
268 8c01c1007a027e0100
269 80 01 d1 00 58 02 71 01 00
```

Use of delimiter between bytes is optional.
A line with only a DID number (no bytes, or only trailing spaces) defines a DID with zero-length payload.

## Usage

```bash
python main.py --devices config/devices.json
```

Options:

```
--devices FILE      Path to the devices JSON file (required)
--interface IFACE   python-can interface (default: socketcan)
--channel   CHAN    CAN channel (default: vcan0)
--delay     MS      Inter-frame delay in ms, all devices (0–200, default: 0)
--errors    PCT     Fault injection rate in %, all devices (0–20, default: 0)
--log-level LEVEL   DEBUG | INFO | WARNING | ERROR (default: INFO)
--doip      [HOST:]PORT  Run in DoIP mode (e.g. 13400 or 0.0.0.0:13400)
```

### Testing with open3e

With `vcan0` up and the simulator running:

```bash
# Read datapoint 256 from device 0x680
open3e --can vcan0 -v -r 256
```

Simulator running with `--doip`:

```bash
# Read datapoint 256 from device 0x680
open3e --doip 127.0.0.1 -v -r 256
```

### Monitoring the CAN bus

```bash
candump vcan0
```

## Protocols

### UDS (ISO 14229) – ReadDataByIdentifier and WriteDataByIdentifier

The main protocol for client/server communication. The simulator responds on `tx + 0x10`:

| Device | Request ID | Response ID |
|---|---|---|
| vcal (HPMUMASTER) | 0x680 | 0x690 |
| vx3 (EMCUMASTER) | 0x6A1 | 0x6B1 |

Supported services: `0x22` ReadDataByIdentifier, `0x2E` WriteDataByIdentifier.

### Viessmann Service 77

A proprietary Viessmann write protocol, discovered via reverse engineering. It operates in parallel with UDS on a dedicated CAN-ID pair and allows writing of data points that are protected against normal WriteDataByIdentifier.

**Background:** Viessmann protects certain data points from accidental writes. A UDS write to a protected DID returns NRC `0x22` (conditionsNotCorrect). Service 77 bypasses this protection and is accepted by real devices for the same DIDs.

**CAN-ID mapping** (derived automatically from the device `tx` address):

| Device | Service 77 Request ID | Service 77 Response ID |
|---|---|---|
| vcal (tx=0x680) | 0x682 | 0x692 |
| vx3 (tx=0x6A1) | 0x6A3 | 0x6B3 |

The offset is always `+0x02` for requests and `+0x12` for responses.

**Frame format** (ISO-TP reassembled payload):

```
Request (9+ bytes):
  Byte 0:    0x77
  Bytes 1–2: DID_HIGH, DID_LOW   (CTR field; e3oncan encodes the DID big-endian here)
  Bytes 3–5: 0x43 0x01 0x82      (fixed Client ID, ignored by the server)
  Bytes 6–7: DID_LOW, DID_HIGH   (DID little-endian — authoritative)
  Byte  8:   length code or data  (if high nibble ≥ 0x8: length code, data at byte 9+;
                                   otherwise byte 8 is the first data byte itself)
  Bytes 9+:  DATA (only when byte 8 is a length code)

Positive response: [0x77] [DID_HIGH] [DID_LOW] [0x44]
Negative response: [0x7F] [0x77]     [NRC]
```

The server does not validate the CTR field. Since e3oncan places the DID bytes (big-endian) in the CTR field, the positive response effectively echoes the DID.

**Protection list (`service77` key in devices.json):**

```json
"vcal": {
  "tx": "0x680",
  "service77": [256, 1100, 1101],
  ...
}
```

DIDs listed under `service77` are protected: a normal WriteDataByIdentifier (0x2E) on any of these DIDs returns NRC `0x22`. Service 77 accepts writes to all known DIDs, including protected ones.

Service 77 is always active for every device – no additional configuration is needed beyond the optional protection list. Both UDS and Service 77 share the same datapoint store, so a value written via Service 77 is immediately visible in UDS reads.

### Collect (cyclic unsolicited TX)

The Viessmann-proprietary broadcast protocol used by E3 devices to push datapoint values to listening clients at fixed intervals. Operates on a separate CAN-ID independent of UDS and Service 77. See `docs/protocols.md` for the full frame format specification.

Configuration is via the `cyclic` block in devices.json. Two encoder types are available:

| `fct` | Description |
|---|---|
| `raw` | Sends the value stored for the DID, or an optional fixed hex string |
| `localtime` | Sends the current local time as 3 bytes `[HH, MM, SS]` |

Each message is sent every `schedule` seconds. With `"onChange": true` it is sent at these times only if its value has changed since it was last sent, as real devices mostly do. The first message after the start is always sent, as is the first one after a gap caused by empty profile cells.

```json
{ "did": 1603,
  "schedule": 1,
  "onChange": true,
  "encoder": { "fct": "raw", "_args": { "val": "" } }
}
```

### Energy meter simulation (E380 CA, E3100CB)

Viessmann energy meters broadcast fixed 8-byte raw CAN frames at a regular
interval without any protocol framing.  The simulator reproduces this behaviour
via the optional `energy_meter` section in the devices JSON file.

Each entry under `energy_meter` defines one simulated meter:

| Key | Description |
|---|---|
| `tx` | CAN-ID on which the frame is broadcast (hex string) |
| `msg` | Fixed 8-byte payload as space-separated hex bytes |
| `schedule` | Broadcast interval in seconds |

If the `energy_meter` section is absent or empty, no energy meters are started.
Energy meter simulation is CAN-only; it is not available in DoIP mode.

See `docs/protocols.md` for the E380 CA and E3100CB frame format details.

## DoIP mode

DoIP (Diagnostics over IP, ISO 13400) allows UDS clients to communicate with
the simulator over TCP instead of CAN.  This is useful for testing
[open3e](https://github.com/open3e/open3e) in DoIP mode without physical
Viessmann hardware.

### Starting in DoIP mode

```bash
# Listen on localhost, standard DoIP port
python main.py --devices config/devices.json --doip

# Listen on all interfaces
python main.py --devices config/devices.json --doip 0.0.0.0
```

When `--doip` is set, `--interface` and `--channel` are ignored – no CAN bus
is opened.  Cyclic (Collect) messages are not sent in DoIP mode.

### Connecting with open3e

```bash
# Read datapoint 256 from the main device (ECU address 0x680)
open3e --doip 127.0.0.1 -tx 0x680 -v -r 256
```

The ECU address (`-tx`) must match the `tx` value in `devices.json`.

### What is supported in DoIP mode

| Feature | DoIP mode |
|---|---|
| ReadDataByIdentifier (0x22) | ✅ |
| WriteDataByIdentifier (0x2E) | ✅ |
| Service 77 protection list (NRC 0x22) | ✅ |
| Fault injection (`--errors`) | ✅ |
| Inter-frame delay (`--delay`) | ✅ |
| Service 77 write protocol | ❌ (CAN-only) |
| Cyclic unsolicited TX (Collect) | ❌ (CAN-only) |
| Energy meter simulation | ❌ (CAN-only) |

### DoIP protocol details

The simulator implements the minimal DoIP subset required by `doipclient`
(the library used by open3e):

| Payload type | Description |
|---|---|
| `0x0005` | Routing Activation Request (client → server) |
| `0x0006` | Routing Activation Response (server → client) |
| `0x8001` | Diagnostic Message (UDS payload, both directions) |
| `0x8002` | Diagnostic Message Positive ACK (server → client) |
| `0x8003` | Diagnostic Message Negative ACK (server → client), code `0x03` for an unknown target address |

The standard DoIP port is 13400.  The target address in the client's request
is the device's `tx` value from `devices.json` (e.g. `0x0680`).

Like a real device, the simulator serves only **one TCP connection at a time**.
All devices can be addressed through this connection.  A new connection replaces
the existing one:

- The old connection is closed as soon as the new one is accepted, even before
  Routing Activation.  A mere port check (e.g. `nc -z`) therefore also
  disconnects the active client.
- A response still pending on the old connection is dropped.  A write request
  that was already processed remains in effect.
- The replacement is logged at INFO level with both peer addresses.


## Robustness testing

### Inter-frame delay

A configurable delay inserted between CAN frames of a UDS or Service 77 response. Tests client timeout and retry behaviour.

```bash
# 50 ms delay between all frames, for all devices
python main.py --devices config/devices.json --delay 50
```

Per-device override: `"delay": 100` in the device entry.

### Fault injection

A configurable percentage of UDS responses can be deliberately corrupted to test client error handling. Fault type is chosen randomly.

```bash
# 10% of responses corrupted, combined with delay
python main.py --devices config/devices.json --delay 50 --errors 10 --log-level DEBUG
```

Per-device override: `"errors": 5.0` in the device entry. A value of 0% (the default) guarantees completely fault-free behaviour.

Available fault types:

| Fault type | Applies to | Description |
|---|---|---|
| `WRONG_DID` | SF + MF | DID bytes in response header replaced with a different value |
| `WRONG_SERVICE` | SF + MF | UDS service byte replaced with `0x00` |
| `SHORT_PAYLOAD` | SF + MF | Last 1–3 bytes of the final frame replaced with padding |
| `WRONG_PADDING` | SF + MF | All `0xCC` padding bytes replaced with `0xAA` |
| `DROP_RANDOM_CF` | MF only | One random Consecutive Frame silently dropped |
| `DROP_LAST_CF` | MF only | Last Consecutive Frame silently dropped |
| `WRONG_SEQ` | MF only | Sequence nibble of one CF corrupted by +1 |
| `DUPLICATE_CF` | MF only | One Consecutive Frame sent twice in a row |
| `TRUNCATED_MF` | MF only | Only the First Frame sent, all CFs dropped |
| `WRONG_LEN` | MF only | Announced total length in the FF header inflated by 1 |

Fault injection applies to UDS and Service 77 responses only. Cyclic collect messages are never faulted.

With `--log-level DEBUG`, every injected fault is logged with its type and the affected bytes.

## CAN-ID address space

| Device | UDS/DoIP Addr | UDS Response | S77 Request | S77 Response | Collect (unsolicited) |
|---|---|---|---|---|---|
| vcal (HPMUMASTER) | 0x680 | 0x690 | 0x682 | 0x692 | 0x693 |
| vx3 (EMCUMASTER) | 0x6A1 | 0x6B1 | 0x6A3 | 0x6B3 | 0x451 |

---

## Docker

The simulator can be run in a Docker container using Docker Compose. No Python
installation is needed on the host – only Docker.

### Files

| File | Description |
|---|---|
| `Dockerfile` | Image definition (Python 3.12-slim + python-can) |
| `docker-compose.yml` | Shared base configuration |
| `docker-compose.can.yml` | CAN mode override |
| `docker-compose.can-vcan1.yml` | CAN mode override for a second instance on vcan1 |
| `docker-compose.doip.yml` | DoIP mode override |
| `docker/entrypoint.sh` | Startup script, reads environment variables |
| `docker/start-can.sh` | Convenience wrapper for CAN mode (vcan0) |
| `docker/start-can-vcan1.sh` | Convenience wrapper for a second CAN instance on vcan1 |
| `docker/start-doip.sh` | Convenience wrapper for DoIP mode |
| `.env.example` | Template for environment variable overrides |

### How it works

The entire project directory is mounted read-only into the container at `/app`.
The path to `devices.json` is passed via the `DEVICES` environment variable,
relative to the project root – exactly as with a direct `python main.py --devices` call.
The `devices.json` file itself contains the paths to the `virtdata_*.txt` value files,
so everything resolves naturally from the same base directory.

### Quick start

**Step 1 – Copy and edit the environment file:**

```bash
cp .env.example .env
# Edit .env to set MODE, DEVICES, and other options
```

**Step 2 – Build the image** (once, or after code changes):

```bash
docker compose -f docker-compose.yml -f docker-compose.doip.yml build
```

**Step 3 – Start:**

```bash
# DoIP mode (no CAN adapter needed):
./docker/start-doip.sh up -d

# CAN mode (requires vcan0 on the host):
./docker/start-can.sh up -d
```

**Step 4 – Connect with open3e (DoIP mode):**

```bash
open3e --doip <host-ip> --tx 0x680 -v -r 256
```

### Using a different devices.json

Set `DEVICES` in `.env` to any path relative to the project root:

```bash
# .env
DEVICES=.local_data/devices.json
```

The referenced `virtdata_*.txt` files are resolved relative to the `devices.json`
location, just as when running `main.py` directly.

### CAN mode prerequisites

```bash
sudo modprobe vcan
sudo ip link add dev vcan0 type vcan
sudo ip link set up vcan0
```

The CAN mode container uses `--network host` so it can access the host's CAN
interface directly.

### Running two parallel CAN instances (vcan0 + vcan1)

To simulate devices on two virtual CAN buses simultaneously, start a second
container using `docker-compose.can-vcan1.yml`. The `-p` flag assigns a
distinct Docker Compose project name so both instances run independently
without interfering with each other:

```bash
# First instance on vcan0 (default)
./docker/start-can.sh up -d

# Second instance on vcan1
./docker/start-can-vcan1.sh up -d
```

The vcan1 instance reads its devices file from `DEVICES_VCAN1` in `.env`
(default: `config/devices_vcan1.json`). All other settings (`LOG_LEVEL`,
`DELAY_MS`, `ERROR_PCT`) are shared from `.env`.

To stop each instance independently:

```bash
./docker/start-can.sh down
./docker/start-can-vcan1.sh down
```

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `MODE` | `can` | `can` or `doip` |
| `DEVICES` | `config/devices.json` | Path to devices.json for vcan0, relative to project root |
| `DEVICES_VCAN1` | `config/devices_vcan1.json` | Path to devices.json for the vcan1 instance |
| `CAN_IFACE` | `vcan0` | CAN mode: interface name on the host |
| `DOIP_ADDR` | `0.0.0.0:13400` | DoIP mode: bind address `[HOST:]PORT` |
| `DELAY` | `0` | Inter-frame delay in ms (0–200) |
| `ERRORS` | `0` | Fault injection rate in % (0–20) |
| `TZ` | `UTC` | Time zone, e.g. `Europe/Berlin`. Used for daily profiles and the `localtime` encoder |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

Example – start DoIP mode using `myconfig/mydevices.json` with debug logging and 10% fault injection:

```bash
DEVICES=myconfig/mydevices.json LOG_LEVEL=DEBUG ERROR_PCT=10 ./docker/start-doip.sh up -d
```

### Monitoring, stopping and cleaning up

```bash
# Watch the logs
docker logs -f e3oncanserver        # CAN mode
docker logs -f e3oncanserver-doip   # DoIP mode

# Stop and remove container:
./docker/start-doip.sh down

# Remove image too:
./docker/start-doip.sh down --rmi local
```

---

## Running the tests

```bash
pytest tests/ -v
```

## Project structure

```
E3onCANserver/
├── simulator/
│   ├── bus.py              # Async python-can wrapper (shared bus, RX dispatch)
│   ├── cyclic.py           # Unsolicited broadcast scheduler for one device
│   ├── datastore.py        # Per-device datapoint storage (dict + resolver API)
│   ├── device.py           # SimulatedDevice: UDS + Service 77 + cyclic workers
│   ├── energy_meter.py     # Periodic raw-frame broadcaster for energy meter simulation
│   ├── faults.py           # Delay and fault injection for UDS / Service 77 responses
│   ├── profile.py          # Daily profiles (CSV) for datapoint values
│   └── protocol/
│       ├── base.py         # Abstract ProtocolHandler base class
│       ├── collect.py      # Segmentation for the Viessmann E3 "collect" protocol
│       ├── encoders.py     # Encoder classes for cyclic (unsolicited) CAN messages
│       ├── isotp.py        # ISO 15765-2 segmentation & reassembly
│       ├── service77.py    # Viessmann proprietary Service 77 write protocol
│       └── uds.py          # UDS services 0x22 / 0x2E (with Service 77 protection)
├── config/
│   └── devices.json        # Example device configuration
├── data/
│   ├── virtdata_680.txt    # Example datapoint values for vcal
│   └── virtdata_6a1.txt    # Example datapoint values for vx3
├── docs/
│   └── protocols.md        # Protocol frame formats used
├── tests/
│   ├── test_collect.py
│   ├── test_datastore.py
│   ├── test_faults.py
│   ├── test_isotp.py
│   ├── test_service77.py
│   └── test_uds.py
├── main.py
├── requirements.txt
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml         # Shared base
├── docker-compose.can.yml     # CAN mode override
├── docker-compose.doip.yml    # DoIP mode override
├── .env.example               # Environment variable template (.env holds local settings)
└── docker/
    ├── entrypoint.sh          # Container startup script
    ├── start-can.sh           # Convenience wrapper for CAN mode
    └── start-doip.sh          # Convenience wrapper for DoIP mode
# Any subdirectory (e.g. .local_data/) can hold alternative devices.json variants
```

## Extending the simulator

### Adding a new UDS service

Edit `simulator/protocol/uds.py`:
1. Add a `_handle_<service>` method.
2. Register it in the `_HANDLERS` dict at the bottom of the class.

### Adding a new protocol

1. Create `simulator/protocol/myproto.py`, sub-class `ProtocolHandler`.
2. In `main.py`, read a `"protocol"` key from the device config entry and
   pass the corresponding class to `SimulatedDevice`.

### Adding a new fault type

Edit `simulator/faults.py`:
1. Add a name to the `FaultType` enum.
2. Implement a `_<name>` method on `FaultInjector`.
3. Register it in `_SF_FAULTS` or `_MF_FAULTS` (or both).

### Dynamic datapoint values

For values that follow the time of day use a [daily profile](#daily-profiles). Other dynamic values can be generated by registering a resolver:

```python
from simulator.datastore import DatapointStore
import struct, time

store: DatapointStore  # obtained from device.datastore

# Register a resolver that returns the current Unix time as uint32
store.register_resolver(0x0200, lambda: struct.pack(">I", int(time.time())))
```

## Changelog
<!--
    Placeholder for the next version (at the beginning of the line):
    ### **WORK IN PROGRESS**
-->
### 0.9.0 (2026-12-14)
* (MyHomeMyData) **Behaviour change:** The DoIP server serves only one TCP connection at a time, like a real device. A new connection replaces the existing one. Previously any number of connections was served in parallel. Clients must use one connection for all devices.
* (MyHomeMyData) **Behaviour change:** DoIP requests to an unknown target address are rejected with a Diagnostic Message Negative ACK (`0x8003`, code `0x03`), like a real device. Previously a positive ACK (`0x8002`) with code `0x03` was sent, which made clients wait for a timeout.
* (MyHomeMyData) Fixed: in DoIP mode the simulator did not shut down while a client was connected (Python 3.12 or newer)
* (MyHomeMyData) Docker: the container in DoIP mode is now named `e3oncanserver-doip`

### 0.8.0 (2026-12-13)
* (MyHomeMyData) Added daily profiles: with the `profile` device option, values of selected DIDs follow a CSV file over the day, for UDS reads and collect messages. Added example config `config/devices_profile.json`.
* (MyHomeMyData) Added option `onChange` for cyclic messages: send only if the value has changed
* (MyHomeMyData) Docker: time zone can be set via `TZ` in `.env` (default: UTC, as before)

### 0.7.0 (2026-11-26)
* (MyHomeMyData) Added `variableLengthDids` device option: list of `[DID, max_len]` pairs for DIDs whose data length may change on WriteDataByIdentifier (1 up to `max_len`), as observed for heating circuit names (DID 627–634) on a Vitodens. Added example config `config/devices_vdens.json`.
* (MyHomeMyData) **Behaviour change:** WriteDataByIdentifier (0x2E) now checks the data length. Fixed-length DIDs (all DIDs not listed in `variableLengthDids`) accept only exactly the stored length; any other length returns NRC `0x13` (incorrectMessageLengthOrInvalidFormat). Previously writes of any length were accepted and stored. Service 77 writes are unchanged.
* (MyHomeMyData) Added DID 627 (heating circuit name, fixed length 40 bytes) to `data/virtdata_680.txt`.
* (MyHomeMyData) Program version shown by `--help` updated (was still 0.6.0).

### 0.6.3 (2026-10-15)
* (MyHomeMyData) CAN TX: frames rejected by the kernel with a transient error (`ENOBUFS`/`EAGAIN`, TX queue of the interface full) are now retried with a short exponential backoff (up to 5 retries, 2–32 ms) instead of being dropped. This prevents truncated multi-frame messages (e.g. Collect broadcasts or ISO-TP responses) under high bus load on real CAN interfaces.

### 0.6.2 (2026-06-27)
* (MyHomeMyData) Service77Handler no longer sends a negative response for frames with an unexpected service ID; it now stays silent, matching the behaviour observed on a real Viessmann device. This is the expected case during a UDS device scan, where udsoncan probes other service IDs on the Service 77 CAN-ID; the previous NRC made udsoncan log a misleading warning, and the client now simply times out and continues, as on real hardware.

### 0.6.1 (2026-05-12)
* (MyHomeMyData) Corrected Service 77 request frame format: DID is little-endian at bytes 6–7; bytes 1–2 carry the CTR field (e3oncan encodes the DID there). Updated tests and documentation accordingly.
* (MyHomeMyData) Corrected Collect protocol documentation: only the low nibble of the length byte determines payload length; high nibble `0x8x` and `0xBx` are both valid on real hardware.

### 0.6.0 (2026-04-23)
* (MyHomeMyData) Added energy meter simulation (E380 CA, E3100CB) via `energy_meter` section in devices JSON
* (MyHomeMyData) Added Docker configuration for simultaneous simulation on vcan1 

### 0.5.3 (2026-04-21)
* (MyHomeMyData) Added possibility to send DIDs of length zero

### 0.5.2 (2026-04-10)
* (MyHomeMyData) Fixed wrong assignment in .env.example

### 0.5.1 (2026-04-01)
* (MyHomeMyData) Added docker files

### 0.5.0 (2026-03-31)
* (MyHomeMyData) Added DoIP (ISO 13400) server for testing open3e in DoIP mode

### 0.4.0 (2026-03-30)
* (MyHomeMyData) Added Viessmann Service 77 proprietary write protocol
* (MyHomeMyData) Added Service 77 protection list for WriteDataByIdentifier (NRC 0x22)

### 0.3.0 (2026-03-29)
* (MyHomeMyData) Added inter-frame delay and fault injection for robustness testing

### 0.2.0 (2026-03-28)
* (MyHomeMyData) Added cyclic unsolicited messages

### 0.1.0 (2026-03-27)
* (MyHomeMyData) Initial version. Created using Claude code.