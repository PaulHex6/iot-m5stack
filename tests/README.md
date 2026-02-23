# Tests — M5Atom monitor

Tests run on standard CPython without hardware.
MicroPython modules (`machine`, `neopixel`, `uasyncio`, etc.) are replaced by mocks defined in `conftest.py`.

Coverage: **main.py 93%, wificonnect.py 63%, total 83%**

## Requirements

```bash
pip install -r tests/requirements.txt
```

## Running tests

```bash
# All tests
pytest tests/

# With test names
pytest tests/ -v

# With coverage report
pytest tests/ --cov=main --cov=wificonnect --cov-report=term-missing

# Single file or test
pytest tests/test_sensor.py -v
pytest tests/test_sensor.py::TestSensorStep::test_stop_after_cooldown -v
```

## Structure

```
tests/
├── conftest.py          — MicroPython mocks + fixtures
├── requirements.txt     — dependencies (pytest, pytest-asyncio)
├── test_sensor.py       — sensor logic (sync)
├── test_queue.py        — queue and backoff (sync)
├── test_async_tasks.py  — async coroutines and init paths
└── test_wificonnect.py  — WiFi module
```

## What is tested

### `test_sensor.py`

| Class | Tests |
|-------|-------|
| `TestGetG` | I2C read: normal, error, short data, i2c=None |
| `TestCalibrateSync` | Calibration: known values, I2C error → fallback 1.0g |
| `TestSensorStep` | Threshold, moving average, START/STOP, cooldown, int timestamp |
| `TestQueueOverflow` | No append when queue is full |
| `TestConsecutiveI2CErrors` | Consecutive I2C errors return (0, 0, 0) |

### `test_queue.py`

| Class | Tests |
|-------|-------|
| `TestQueue` | Empty on start, ordering, MAX_QUEUE limit |
| `TestBackoff` | Doubling, BACKOFF_MAX cap, reset after success |
| `TestUploadLogic` | Remove sent items, keep new ones, block when offline/None |
| `TestTimestamps` | int vs float, EPOCH_OFFSET in both event types |

### `test_async_tasks.py`

| Class | Tests |
|-------|-------|
| `TestInitPaths` | Config from file, missing accelerometer, I2C exception, `_fatal_error` |
| `TestTaskSensor` | START/STOP in queue, LED, WDT.feed, reset on I2C errors |
| `TestTaskUploader` | Empty queue, no WiFi, success, exception, backoff |
| `TestTaskEnsureWifi` | wlan=None, reconnect, WiFi restored → NTP, already connected |
| `TestMainCoroutine` | WDT init, NTP on WiFi, offline start, WiFi exception |

### `test_wificonnect.py`

| Class | Tests |
|-------|-------|
| `TestUrlDecode` | ASCII, +→space, %XX, malformed sequences |
| `TestParsePostBody` | key=val pairs, missing fields, = in value |
| `TestSaveCredentials` | URL decoding on save |
| `TestAutoConnect` | Success, offline, missing file, empty SSID → AP mode |

## Hardware tests (outside pytest scope)

| Area | Reason |
|------|--------|
| Real ADXL345 read | Physical I2C bus |
| Watchdog (WDT) | ESP32-specific |
| WiFi/NTP in the field | Real network required |
| Long-term stability | Time and target environment |

## Mocks — quick start

```python
from conftest import FakeI2C, FakeWLAN, FakeWDT

# Control accelerometer read
def test_example(monitor, fake_i2c):
    fake_i2c.set_accel_g(gz=1.0)       # 1g on Z axis
    ax, ay, az = monitor._get_g()
    assert abs(az - 1.0) < 0.01

# Simulate I2C error
def test_i2c_error(monitor, fake_i2c):
    fake_i2c.raise_on_read = True
    assert monitor._get_g() == (0.0, 0.0, 0.0)

# Test START logic
def test_start(monitor):
    monitor.config['threshold'] = 0.035
    _, _, _, _, event, _ = monitor._sensor_step(
        0.1, 0.0, 0.0, [0.1]*5,
        is_running=False, start_ts=0, last_vib_ts=0, now=1000.0
    )
    assert event['status'] == 'WORKING_START'
```
