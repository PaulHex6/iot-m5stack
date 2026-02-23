# M5Atom Lite + ADXL345 — machine runtime monitor

MicroPython firmware for the M5Stack Atom Lite that tracks machine on/off cycles using vibration detection. The device mounts directly on a machine, detects when it starts and stops running via an ADXL345 accelerometer, and reports timestamped events to a REST API over WiFi. Designed for unattended industrial use with OTA updates, watchdog recovery, and offline buffering.

<img src="images/m5stack.jpg" width="50%">

## Hardware

| Part | Description |
|------|-------------|
| M5Stack Atom Lite | ESP32-PICO, 1× WS2812 LED |
| ADXL345 | 3-axis I2C accelerometer, address 0x53 |

```
ADXL345 → Atom Lite
SDA     → GPIO 26
SCL     → GPIO 32
VCC     → 3.3V
GND     → GND
```

## Files

```
├── boot.py              — crash counter + OTA rollback
├── main.py              — core logic: sensor, async tasks, watchdog
├── wificonnect.py       — Wifi management, AP configuration portal
├── ota.py               — OTA update: download, SHA256 verify, backup, rollback
├── version.json         — current firmware version
├── config.json.example  — configuration template (copy to config.json on device)
├── secrets.json.example — Wifi credentials template (copy to secrets.json on device)
└── tests/               — pytest tests (see tests/README.md)
```

`config.json` and `secrets.json` are excluded from the repo — create them directly on the device.

## First run

On first boot (no `secrets.json`) the device creates an `IOT-SETUP` Wi-Fi network.
Connect to it and open `http://192.168.4.1` to set your Wi-Fi credentials and API URL.

You can also create `secrets.json` manually on the device:

```json
{
  "wifi_ssid": "YourNetwork",
  "wifi_pass": "YourPassword"
}
```

## Configuration

Create `config.json` on the device (see `config.json.example`):

```json
{
  "api_url": "https://atom-test.free.beeceptor.com/events",
  "threshold": 0.030,
  "device_id": "device-001",
  "ota_url_base": "",
  "ota_interval_sec": 21600
}
```

| Key | Default | Description |
|-----|---------|-------------|
| `api_url` | `https://atom-test.free.beeceptor.com/events` | POST endpoint for events |
| `threshold` | `0.030` | Vibration threshold in g |
| `device_id` | `device-001` | Device identifier included in every event |
| `ota_url_base` | `""` | OTA server base URL (empty = OTA disabled) |
| `ota_interval_sec` | `21600` | OTA check interval in seconds (default 6 h) |

## Test endpoint (Beeceptor)

The default `api_url` points to `https://atom-test.free.beeceptor.com/events` — a free mock HTTP endpoint provided by [Beeceptor](https://beeceptor.com).

**What it does:** accepts any POST request and returns `200 OK` without storing data permanently. Ideal for verifying the device sends correct payloads before connecting to a real backend.

**How to inspect requests:** open `https://beeceptor.com/console/atom-test` in a browser to see all incoming POST payloads in real time.

**Limit:** the free tier allows ~50 requests/day. Replace `api_url` with your own server for production use.

## Event format

The device sends a JSON array via POST:

```json
[
  {
    "status": "WORKING_START",
    "ts": 1737540000,
    "device_id": "device-001",
    "debug": { "uptime_sec": 3600, "mem_free": 48320, "rssi": -62, "queue_depth": 0, "i2c_errors": 0, "firmware": "1.0", "crash_count": 0 }
  },
  {
    "status": "WORKING_STOP",
    "ts": 1737540120,
    "duration_sec": 120.0,
    "device_id": "device-001",
    "debug": { ... }
  },
  {
    "status": "HEARTBEAT",
    "ts": 1737540060,
    "device_id": "device-001",
    "vibration": 0.012,
    "accel_x": 0.004, "accel_y": -0.002, "accel_z": 1.001,
    "debug": { ... }
  }
]
```

`ts` is a UNIX timestamp (UTC). `duration_sec` is only present in `WORKING_STOP`.

## LED signals

| Color | Pattern | State |
|-------|---------|-------|
| Orange | Solid | Boot / initializing |
| Orange | Fast blink | Button countdown (5 s to AP mode) |
| Green | 1× flash | Wifi connected |
| Blue | Solid | Machine running |
| Off | — | Idle (machine stopped, Wifi OK) |
| Red | Slow blink 1 Hz | No Wifi |
| Cyan | Slow blink | AP config mode (`IOT-SETUP`) |
| Red | Fast blink 5 Hz | Critical error (I2C) → restart in 30 s |

Hold the button for 5 seconds at any time to restart into `IOT-SETUP` mode.

## OTA updates

Set `ota_url_base` in `config.json` to enable. The device fetches:

```
{ota_url_base}/firmware/{device_id}/manifest.json
```

every `ota_interval_sec` seconds. If the version differs it downloads files, verifies SHA256, backs up current files and restarts.

**Crash-safe rollback:** if the new firmware crashes 5 times in a row, `boot.py` automatically restores `.bak` files.

Manifest format:

```json
{
  "version": "1.1",
  "files": {
    "main.py": {
      "url": "https://example.com/firmware/device-001/main.py",
      "sha256": "a1b2c3..."
    }
  }
}
```

## Requirements

- M5Stack Atom Lite (ESP32-PICO)
- MicroPython >= 1.20 with modules: `uasyncio`, `urequests`, `ntptime`, `uhashlib`
