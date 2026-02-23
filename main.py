# main.py — M5Stack Atom Lite + ADXL345, detecting machine on/off and sending logs to the server
# Version v1.0

import machine
import os
import time
import struct
import math
import json
import gc
import urequests
import uasyncio as asyncio
import ntptime
from neopixel import NeoPixel
import wificonnect
import ota

FW_VERSION = '1.0'

# --- CONFIGURATION ---
CONFIG_FILE   = 'config.json'
FORCE_AP_FLAG = 'ap_mode.flag'   # flag created by _task_button → AP after restart

# --- HARDWARE ---
PIN_SDA    = 26
PIN_SCL    = 32
PIN_LED    = 27
PIN_BTN    = 39   # M5Atom Lite button (active LOW)
ADDR_ACCEL = 0x53

# --- LED COLORS ---
C_BOOT       = (255, 100,   0)  # Orange — boot / initializing / button countdown
C_IDLE       = (  0,   0,   0)  # Off    — idle (machine stopped, WiFi OK)
C_WORK       = (  0,   0, 255)  # Blue   — machine running
C_ERR        = (255,   0,   0)  # Red    — critical error (fast blink) / no WiFi
C_WIFI_OK    = (  0, 255,   0)  # Green  — WiFi connected (flash) / upload OK (2× flashes)
C_UPLOAD_ERR = (255, 200,   0)  # Yellow — upload error / backoff (2× flashes)
C_AP         = (  0, 200, 255)  # Cyan   — AP config mode (slow blink)

# --- LOGIC PARAMETERS ---
THRESHOLD    = 0.030   # Vibration threshold (g)
STOP_DELAY_SEC = 5.0   # Silence time before machine is considered stopped
MIN_RUN_SEC  = 5.0     # Minimum vibration time to register as running (filters impacts/loading)
MAX_QUEUE    = 100     # Max events in RAM buffer
HEARTBEAT_INTERVAL = 60     # Heartbeat every 60 seconds
NTP_SYNC_INTERVAL  = 21600  # NTP resync every 6 hours

# --- UPLOAD BACKOFF ---
BACKOFF_START = 3      # Seconds
BACKOFF_MAX   = 1800   # 30 minutes

# --- WATCHDOG ---
WDT_TIMEOUT_MS = 600000  # 10 minutes — reset if loop hangs

# Offset between ESP epoch (2000-01-01) and UNIX epoch (1970-01-01)
EPOCH_OFFSET = 946684800

# Number of consecutive I2C errors before triggering a reset
MAX_I2C_ERRORS = 40  # ~2.0 seconds at LOOP_DELAY=0.05


class AsyncMonitor:

    def __init__(self):
        self.np  = NeoPixel(machine.Pin(PIN_LED), 1)
        self.wdt = None   # started after WiFi init to avoid timeout during connect
        self.wlan = None
        self.is_connected = False
        self.queue = []
        self.i2c   = None
        self._boot_time = time.time()
        self._i2c_error_count = 0
        self._upload_confirmed = False
        self._last_ax = 0.0
        self._last_ay = 0.0
        self._last_az = 0.0
        self._last_avg_vib = 0.0
        self._last_ntp_sync = 0

        self.set_led(C_BOOT)
        self.config = self._load_config()

        self._init_i2c()

        # Synchronous calibration (blocking, 1 second) — once on boot
        self.baseline_g = self._calibrate_sync()
        print(f"Baseline G: {self.baseline_g:.4f}")
        self.set_led(C_IDLE)

    # -------------------------------------------------------------------------
    # Initialization
    # -------------------------------------------------------------------------

    def _load_config(self):
        defaults = {
            "api_url":   "https://atom-test.free.beeceptor.com/events",
            "threshold": THRESHOLD,
            "device_id": "device-001",
        }
        try:
            with open(CONFIG_FILE, 'r') as f:
                defaults.update(json.load(f))
            print(f"Config: device={defaults['device_id']} threshold={defaults['threshold']} ota={defaults.get('ota_url_base', '(none)')}")
        except Exception:
            print("Config: file missing — using defaults")
        return defaults

    def _init_i2c(self):
        """Initialize I2C and verify accelerometer presence."""
        try:
            # SoftI2C recommended for Grove port (avoids hardware I2C conflicts after restart)
            # freq=100000 instead of 400000 — 400 kHz causes ETIMEDOUT with clock stretching
            self.i2c = machine.SoftI2C(
                scl=machine.Pin(PIN_SCL),
                sda=machine.Pin(PIN_SDA),
                freq=100000,
            )
            found = self.i2c.scan()
            if ADDR_ACCEL not in found:
                print(f"ERROR: accelerometer 0x{ADDR_ACCEL:02X} not found. Found: {[hex(a) for a in found]}")
                self._fatal_error()
            self.i2c.writeto_mem(ADDR_ACCEL, 0x2D, b'\x08')  # Power ON
            self.i2c.writeto_mem(ADDR_ACCEL, 0x31, b'\x08')  # Full resolution ±2g
            print("I2C OK")
        except Exception as e:
            print(f"I2C init error: {e}")
            self._fatal_error()

    def _fatal_error(self):
        """Critical hardware error: blink red for 30s, then restart."""
        print("FATAL ERROR — restarting in 30s")
        deadline = time.time() + 30
        while time.time() < deadline:
            self.set_led(C_ERR)
            time.sleep(0.15)
            self.set_led(C_IDLE)
            time.sleep(0.15)
        machine.reset()

    # -------------------------------------------------------------------------
    # Sensor read
    # -------------------------------------------------------------------------

    def _get_g(self):
        """Read raw data from ADXL345. Returns (0.0, 0.0, 0.0) on error."""
        if self.i2c is None:
            return (0.0, 0.0, 0.0)
        try:
            data = self.i2c.readfrom_mem(ADDR_ACCEL, 0x32, 6)
            if len(data) < 6:
                print(f"I2C: short read ({len(data)} bytes)")
                return (0.0, 0.0, 0.0)
            x, y, z = struct.unpack('<hhh', data)
            f = 0.0039
            return (x * f, y * f, z * f)
        except Exception as e:
            self._i2c_error_count += 1
            print(f"I2C read error: {e}")
            return (0.0, 0.0, 0.0)

    def _calibrate_sync(self):
        """Takes 20 samples over 1s and computes the zero point.

        ADXL345 at rest always reads ~1g (gravity).
        If average < 0.1g all readings were zero, likely an I2C error,
        so 1.0g is used as fallback instead of a faulty zero.
        """
        samples = []
        for _ in range(20):
            ax, ay, az = self._get_g()
            samples.append(math.sqrt(ax**2 + ay**2 + az**2))
            time.sleep(0.05)
        if not samples:
            return 1.0
        avg = sum(samples) / len(samples)
        if avg < 0.1:
            print(f"WARNING: calibration returned {avg:.4f}g — using fallback 1.0g")
            return 1.0
        return avg

    # -------------------------------------------------------------------------
    # Sensor logic — extracted to a separate method for testability
    # -------------------------------------------------------------------------

    def _sensor_step(self, ax, ay, az, history, is_running, start_ts, last_vib_ts, now,
                     start_emitted=False):
        """Single iteration of detection logic — pure (no side effects).

        Parameters:
            ax, ay, az    — accelerometer reading in g
            history       — list of last 5 vibration values (mutated in-place)
            is_running    — whether the machine is currently running
            start_ts      — START timestamp of the current work session
            last_vib_ts   — timestamp of the last detected vibration
            now           — current time (time.time())
            start_emitted — whether START has already been emitted (MIN_RUN_SEC delay)

        Returns: (is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted)
            event — dict to add to the queue, or None
        """
        threshold = self.config['threshold']

        mag = math.sqrt(ax**2 + ay**2 + az**2)
        vib = abs(mag - self.baseline_g)

        history.pop(0)
        history.append(vib)
        avg_vib = sum(history) / len(history)

        vibrating = avg_vib > threshold
        event = None

        if vibrating:
            last_vib_ts = now
            if not is_running:
                is_running = True
                start_ts = now
            # Delayed START — emit only after MIN_RUN_SEC of continuous vibration
            if is_running and not start_emitted and (now - start_ts) >= MIN_RUN_SEC:
                start_emitted = True
                event = {
                    'status': 'WORKING_START',
                    'ts': int(start_ts) + EPOCH_OFFSET,  # timestamp of actual start, not delayed
                    'device_id': self.config['device_id'],
                }
        else:
            if is_running and (now - last_vib_ts) > STOP_DELAY_SEC:
                is_running = False
                if start_emitted:
                    duration = max(0.0, last_vib_ts - start_ts)
                    event = {
                        'status': 'WORKING_STOP',
                        'ts': int(now) + EPOCH_OFFSET,
                        'duration_sec': round(duration, 2),
                        'device_id': self.config['device_id'],
                    }
                start_emitted = False

        return is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted

    # -------------------------------------------------------------------------
    # LED
    # -------------------------------------------------------------------------

    def set_led(self, color):
        self.np[0] = color
        self.np.write()

    # -------------------------------------------------------------------------
    # Debug metadata
    # -------------------------------------------------------------------------

    def _debug_payload(self):
        """Build debug metadata dict for event enrichment."""
        debug = {
            'uptime_sec': int(time.time() - self._boot_time),
            'mem_free': gc.mem_free(),
            'queue_depth': len(self.queue),
            'i2c_errors': self._i2c_error_count,
            'firmware': FW_VERSION,
            'crash_count': ota.get_crash_count(),
        }
        try:
            if self.wlan and self.wlan.isconnected():
                debug['rssi'] = self.wlan.status('rssi')
        except Exception:
            pass
        return debug

    # -------------------------------------------------------------------------
    # Async tasks
    # -------------------------------------------------------------------------

    async def _task_ensure_wifi(self):
        """WiFi monitor task — reconnects and resyncs NTP when connection is lost."""
        while True:
            if self.wlan is None:
                await asyncio.sleep(30)
                continue

            if not self.wlan.isconnected():
                self.is_connected = False
                try:
                    self.wlan.connect()
                except Exception as e:
                    print(f"WiFi reconnect error: {e}")
                # Blink red for 10s while waiting for reconnect
                for _ in range(10):
                    self.set_led(C_ERR)
                    await asyncio.sleep(0.5)
                    self.set_led(C_IDLE)
                    await asyncio.sleep(0.5)
            else:
                now = time.time()
                do_ntp = (not self.is_connected) or (now - self._last_ntp_sync > NTP_SYNC_INTERVAL)
                if do_ntp:
                    if not self.is_connected:
                        print("WiFi restored — syncing NTP...")
                    else:
                        print("NTP resync (6h)...")
                    try:
                        ntptime.settime()
                        self._last_ntp_sync = time.time()
                        print("NTP OK")
                    except Exception as e:
                        print(f"NTP error: {e}")
                    if not self.is_connected:
                        self.is_connected = True
                        self.set_led(C_WIFI_OK)
                        await asyncio.sleep(1)
                        self.set_led(C_IDLE)

                await asyncio.sleep(10)

    async def _task_uploader(self):
        """Queue consumer: sends logs to the API with exponential backoff."""
        backoff = BACKOFF_START

        while True:
            if not self.queue:
                await asyncio.sleep(1)
                continue

            if self.wlan is None or not self.wlan.isconnected():
                print(f"No network. Queue: {len(self.queue)}. Backoff: {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX)
                continue

            url = self.config['api_url']

            # Copy queue snapshot — sensor may append new events concurrently
            payload = self.queue[:]
            try:
                print(f">> Sending {len(payload)} events → {url}")
                res = urequests.post(url, json=payload, timeout=10)
                status = res.status_code
                res.close()
                if status in (200, 201):
                    # Remove only what was sent; new entries added during upload stay
                    self.queue = self.queue[len(payload):]
                    backoff = BACKOFF_START
                    if not self._upload_confirmed:
                        self._upload_confirmed = True
                        ota.reset_crash_count()
                    gc.collect()
                    print(">> OK")
                else:
                    raise Exception(f"HTTP {status}")
            except Exception as e:
                print(f"!! Upload error: {e}. Backoff: {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX)

            await asyncio.sleep(0.1)

    async def _task_sensor(self):
        """Producer: sensor read, START/STOP state machine, WDT feed."""
        history = [0.0] * 5
        is_running        = False
        start_ts          = 0
        last_vib_ts       = 0
        start_emitted     = False
        consecutive_errors = 0

        print(f"Sensor OK — threshold={self.config['threshold']} baseline={self.baseline_g:.4f}")
        while True:
            if self.wdt:
                self.wdt.feed()

            ax, ay, az = self._get_g()

            if (ax, ay, az) == (0.0, 0.0, 0.0):
                consecutive_errors += 1
                if consecutive_errors >= MAX_I2C_ERRORS:
                    print(f"!! {MAX_I2C_ERRORS} consecutive I2C errors — restarting")
                    machine.reset()
            else:
                consecutive_errors = 0

            self._last_ax = ax
            self._last_ay = ay
            self._last_az = az

            now = time.time()
            is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted = self._sensor_step(
                ax, ay, az, history, is_running, start_ts, last_vib_ts, now, start_emitted
            )
            self._last_avg_vib = avg_vib

            if event:
                event['debug'] = self._debug_payload()
                if len(self.queue) < MAX_QUEUE:
                    self.queue.append(event)
                    if event['status'] == 'WORKING_START':
                        self.set_led(C_WORK)
                        print(f"[{now}] START")
                    else:
                        self.set_led(C_IDLE)
                        print(f"[{now}] STOP (duration: {event['duration_sec']:.1f}s)")
                else:
                    print(f"!! Queue full ({MAX_QUEUE}) — {event['status']} dropped")

            await asyncio.sleep(0.05)

    async def _task_button(self):
        """Monitor button — hold 5s at runtime to restart into AP config mode.

        Writes FORCE_AP_FLAG and calls machine.reset() instead of starting AP
        directly, so the watchdog is not blocked during the configuration server.
        The __main__ block reads the flag before WDT init and starts AP safely.
        """
        btn = machine.Pin(PIN_BTN, machine.Pin.IN)
        while True:
            if not btn.value():  # active LOW — pressed
                t_start = time.time()
                while not btn.value():
                    elapsed = time.time() - t_start
                    if elapsed >= 5.0:
                        print("Button held 5s — restarting to AP mode")
                        self.set_led(C_ERR)
                        try:
                            with open(FORCE_AP_FLAG, 'w') as f:
                                f.write('1')
                        except Exception as e:
                            print(f"Error writing AP flag: {e}")
                        await asyncio.sleep(0.3)
                        machine.reset()
                    # Orange blink as countdown indicator
                    self.set_led(C_BOOT if int(elapsed * 5) % 2 == 0 else C_IDLE)
                    await asyncio.sleep(0.1)
                self.set_led(C_IDLE)  # released too early — return to normal state
            await asyncio.sleep(0.1)

    async def _task_ota(self):
        """Periodic OTA check — starts immediately after WiFi connects, then every interval."""
        ota_interval = self.config.get('ota_interval_sec', 21600)

        # Wait for WiFi connection
        while not self.is_connected:
            await asyncio.sleep(5)

        while True:
            ota_url_base = self.config.get('ota_url_base', '')
            if ota_url_base and self.wlan and self.wlan.isconnected():
                gc.collect()
                try:
                    if ota.check_and_apply(ota_url_base, self.config['device_id']):
                        print('OTA: update applied — restarting...')
                        machine.reset()
                except Exception as e:
                    print(f'OTA check error: {e}')

            await asyncio.sleep(ota_interval)

    async def _task_heartbeat(self):
        """Send accelerometer heartbeat to API every HEARTBEAT_INTERVAL seconds."""
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)

            if len(self.queue) >= MAX_QUEUE:
                continue

            vibration = round(self._last_avg_vib, 4)
            print(f"[HB] vibration={vibration:.4f} accel_x={self._last_ax:.3f} accel_y={self._last_ay:.3f} accel_z={self._last_az:.3f}")
            event = {
                'status': 'HEARTBEAT',
                'ts': int(time.time()) + EPOCH_OFFSET,
                'device_id': self.config['device_id'],
                'accel_x': round(self._last_ax, 4),
                'accel_y': round(self._last_ay, 4),
                'accel_z': round(self._last_az, 4),
                'vibration': vibration,
                'debug': self._debug_payload(),
            }
            self.queue.append(event)

    async def main(self):
        # 1. WiFi (blocking at startup)
        try:
            self.wlan = wificonnect.auto_connect()
            if self.wlan and self.wlan.isconnected():
                try:
                    ntptime.settime()
                    print("NTP OK")
                except Exception as e:
                    print(f"NTP error: {e}")
                self.is_connected = True
                self.set_led(C_WIFI_OK)
                time.sleep(1)
                self.set_led(C_IDLE)
            else:
                print("Starting offline — no time synchronization")
        except Exception as e:
            print(f"WiFi init error: {e}")
            self.wlan = None

        # 2. Watchdog starts after blocking WiFi initialization
        #    (WiFi connect can take up to 15s — WDT must not fire during that time)
        self.wdt = machine.WDT(timeout=WDT_TIMEOUT_MS)
        print(f"=== FW v{FW_VERSION} | WDT {WDT_TIMEOUT_MS // 1000}s ===")

        # 3. Async tasks
        asyncio.create_task(self._task_ensure_wifi())
        asyncio.create_task(self._task_uploader())
        asyncio.create_task(self._task_button())
        asyncio.create_task(self._task_ota())
        asyncio.create_task(self._task_heartbeat())
        await self._task_sensor()  # main loop — keeps the event loop running


# --- STARTUP ---
if __name__ == '__main__':
    # Check AP flag (set by button during runtime) and startup button — before WDT init
    _np = NeoPixel(machine.Pin(PIN_LED), 1)

    _force_ap = False
    try:
        os.stat(FORCE_AP_FLAG)
        os.remove(FORCE_AP_FLAG)
        print("AP mode forced — flag found")
        _force_ap = True
    except OSError:
        pass

    if not _force_ap:
        # Also check if button is held at startup
        _btn = machine.Pin(PIN_BTN, machine.Pin.IN)
        if not _btn.value():
            print("Button held at startup — hold 5s for AP mode...")
            _np[0] = C_BOOT
            _np.write()
            _t = time.time()
            while not _btn.value():
                if time.time() - _t >= 5.0:
                    _force_ap = True
                    break
                time.sleep(0.1)

    if _force_ap:
        print("Starting AP configuration mode...")
        _np[0] = C_AP
        _np.write()
        wificonnect.start_ap_server()  # resets after config or timeout (300s)

    try:
        monitor = AsyncMonitor()
        asyncio.run(monitor.main())
    except Exception as e:
        # Top-level crash recovery
        print(f"MAIN CRASH: {e}")
        time.sleep(3)
        machine.reset()
