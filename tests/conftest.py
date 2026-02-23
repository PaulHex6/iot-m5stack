# conftest.py — MicroPython module mocks for desktop tests
#
# Installs fake modules into sys.modules BEFORE main.py / wificonnect.py are imported.
# Note: wificonnect is NOT mocked — the real module is imported
# (its dependencies network/socket/machine are mocked), so pytest-cov
# measures its actual coverage.

import sys
import os
import struct
import types
import pytest

# Add the project root to the path so 'import main' and 'import wificonnect' work
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


# =============================================================================
# Fake helper classes — exported for use in tests
# =============================================================================

class FakePin:
    IN  = 1
    OUT = 0

    def __init__(self, pin, *args, **kwargs):
        self.pin = pin

    def value(self):
        return 1  # default: not pressed (active LOW)


class FakeNeoPixel:
    def __init__(self, pin, n):
        self.data = [(0, 0, 0)] * n

    def __setitem__(self, i, v):
        self.data[i] = v

    def __getitem__(self, i):
        return self.data[i]

    def write(self):
        pass


class FakeI2C:
    """Configurable machine.I2C implementation for tests."""

    def __init__(self):
        self.scan_result   = [0x53]   # ADXL345 present by default
        self._read_data    = {}       # reg (int) → bytes
        self.raise_on_read = False    # True = simulate I2C error
        self.write_calls   = []       # writeto_mem call history

    def scan(self):
        return self.scan_result

    def writeto_mem(self, addr, reg, data):
        self.write_calls.append((addr, reg, bytes(data)))

    def readfrom_mem(self, addr, reg, length):
        if self.raise_on_read:
            raise OSError("I2C read failed (mock)")
        return self._read_data.get(reg, bytes(length))

    def set_accel_xyz(self, x=0, y=0, z=0):
        """Set ADXL345 read value in raw units (1 unit ≈ 0.0039g)."""
        self._read_data[0x32] = struct.pack('<hhh', x, y, z)

    def set_accel_g(self, gx=0.0, gy=0.0, gz=1.0):
        """Set ADXL345 read value in g units."""
        f = 0.0039
        self.set_accel_xyz(int(gx / f), int(gy / f), int(gz / f))


class FakeWDT:
    def __init__(self, **kwargs):
        self.feed_count = 0

    def feed(self):
        self.feed_count += 1


class FakeWLAN:
    def __init__(self, mode=0):
        self._connected = False
        self._rssi = -55
        self.mode = mode
        self.connect_calls = []

    def active(self, v=None):
        pass

    def isconnected(self):
        return self._connected

    def connect(self, ssid='', pw=''):
        self.connect_calls.append((ssid, pw))

    def ifconfig(self):
        return ('192.168.1.100', '255.255.255.0', '192.168.1.1', '8.8.8.8')

    def config(self, **kwargs):
        pass

    def status(self, key=None):
        if key == 'rssi':
            return self._rssi
        return 0


# =============================================================================
# Install MicroPython modules into sys.modules
# =============================================================================

def _install_machine_mock():
    mod = types.ModuleType('machine')
    mod.Pin     = FakePin
    mod.I2C     = lambda *a, **kw: FakeI2C()
    mod.SoftI2C = lambda *a, **kw: FakeI2C()
    mod.WDT     = FakeWDT

    def fake_reset():
        raise SystemExit("machine.reset() called")

    mod.reset = fake_reset
    sys.modules['machine'] = mod
    return mod


def _install_neopixel_mock():
    mod = types.ModuleType('neopixel')
    mod.NeoPixel = FakeNeoPixel
    sys.modules['neopixel'] = mod


def _install_asyncio_mock():
    """Map uasyncio to standard CPython asyncio."""
    import asyncio as _real_asyncio
    mod = types.ModuleType('uasyncio')
    mod.sleep        = _real_asyncio.sleep
    mod.create_task  = _real_asyncio.ensure_future
    mod.run          = _real_asyncio.run
    mod.get_event_loop = _real_asyncio.get_event_loop
    sys.modules['uasyncio'] = mod


def _install_ntptime_mock():
    mod = types.ModuleType('ntptime')
    mod.settime = lambda: None
    sys.modules['ntptime'] = mod


def _install_urequests_mock():
    class FakeResponse:
        status_code = 200
        content = b''
        def close(self): pass

    mod = types.ModuleType('urequests')
    mod.post = lambda url, **kw: FakeResponse()
    mod.get = lambda url, **kw: FakeResponse()
    sys.modules['urequests'] = mod
    return mod


def _install_network_mock():
    mod = types.ModuleType('network')
    mod.STA_IF = 0
    mod.AP_IF  = 1
    mod.WLAN   = FakeWLAN
    sys.modules['network'] = mod
    return mod


def _install_socket_mock():
    mod = types.ModuleType('socket')
    mod.AF_INET      = 2
    mod.SOCK_STREAM  = 1
    mod.SOL_SOCKET   = 1
    mod.SO_REUSEADDR = 2
    sys.modules['socket'] = mod


def _install_gc_mock():
    """Mock gc module for MicroPython compatibility."""
    import gc as _real_gc
    # Patch mem_free onto the real gc module (MicroPython-specific function)
    if not hasattr(_real_gc, 'mem_free'):
        _real_gc.mem_free = lambda: 48000
    # gc is already available in CPython, no need to add to sys.modules


def _install_uhashlib_mock():
    """Mock uhashlib using CPython's hashlib."""
    import hashlib
    mod = types.ModuleType('uhashlib')

    class FakeSHA256:
        def __init__(self, data=b''):
            self._h = hashlib.sha256(data)
        def update(self, data):
            self._h.update(data)
        def digest(self):
            return self._h.digest()

    mod.sha256 = FakeSHA256
    sys.modules['uhashlib'] = mod


# Installed at conftest load time (before any test file is imported)
# Note: wificonnect is intentionally NOT mocked — the real module is used
_machine_mod   = _install_machine_mock()
_urequests_mod = _install_urequests_mock()
_network_mod   = _install_network_mock()

_install_neopixel_mock()
_install_asyncio_mock()
_install_ntptime_mock()
_install_socket_mock()
_install_gc_mock()
_install_uhashlib_mock()


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def fake_i2c():
    """FakeI2C with default 0g reading on all axes."""
    i2c = FakeI2C()
    i2c.set_accel_xyz(0, 0, 0)
    return i2c


@pytest.fixture
def monitor(fake_i2c):
    """Create AsyncMonitor with mocked dependencies.

    Attaches a controlled fake_i2c and zeroes the baseline (simplifies tests).
    """
    from main import AsyncMonitor
    m = AsyncMonitor()
    m.i2c = fake_i2c
    m.baseline_g = 0.0
    return m


@pytest.fixture
def urequests_mock():
    """urequests module for configuring behavior in tests."""
    return _urequests_mod


@pytest.fixture
def network_mock():
    """network module for configuring behavior in tests."""
    return _network_mod
