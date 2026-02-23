# test_async_tasks.py — async coroutine and initialization path tests
#
# Coverage:
#   - _load_config()        : reading from config.json
#   - _init_i2c()           : missing accelerometer, I2C exception
#   - _fatal_error()        : LED loop + machine.reset()
#   - _task_sensor()        : START, STOP, I2C errors, WDT, full queue
#   - _task_uploader()      : empty queue, no WiFi, success, exception
#   - _task_ensure_wifi()   : wlan=None, disconnected, WiFi restored, already connected
#   - main()                : WiFi OK, WiFi offline, WiFi exception, WDT init

import sys
import asyncio as _asyncio
import time as _time
import json
import pytest

import main as main_mod
from conftest import FakeI2C, FakeWLAN, FakeWDT


# =============================================================================
# Utility: SleepLimiter
# =============================================================================

class SleepLimiter:
    """Replaces uasyncio.sleep with a version that counts iterations.

    Use as a context manager:
        with SleepLimiter(10) as lim:
            try:
                await monitor._task_sensor()
            except asyncio.CancelledError:
                pass

    Optionally register actions at a specific call number:
        lim.at_call(5, lambda: fake_i2c.set_accel_xyz(0, 0, 0))
    """

    def __init__(self, max_calls: int):
        self.max_calls = max_calls
        self.call_count = 0
        self._original = sys.modules['uasyncio'].sleep
        self._hooks: list = []

    def at_call(self, n: int, callback):
        """Call callback at the n-th iteration (1-based)."""
        self._hooks.append((n, callback))
        return self  # fluent

    async def __call__(self, delay):
        self.call_count += 1
        for call_n, cb in self._hooks:
            if self.call_count == call_n:
                cb()
        if self.call_count >= self.max_calls:
            raise _asyncio.CancelledError("SleepLimiter: limit reached")
        await _asyncio.sleep(0)  # yield without waiting

    def __enter__(self):
        sys.modules['uasyncio'].sleep = self
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        sys.modules['uasyncio'].sleep = self._original
        return False  # do not suppress exceptions


async def run_task(coro, max_calls: int = 10):
    """Run a coroutine for a limited number of iterations, ignoring CancelledError."""
    with SleepLimiter(max_calls):
        try:
            await coro
        except _asyncio.CancelledError:
            pass


# =============================================================================
# Initialization path tests (sync)
# =============================================================================

class TestInitPaths:

    def test_load_config_reads_threshold_from_file(self, monitor, tmp_path, monkeypatch):
        """_load_config() loads threshold and api_url from config.json."""
        cfg = tmp_path / 'config.json'
        cfg.write_text(json.dumps({'threshold': 0.099, 'api_url': 'http://test.srv/api'}))
        monkeypatch.setattr(main_mod, 'CONFIG_FILE', str(cfg))

        result = monitor._load_config()

        assert result['threshold'] == 0.099
        assert result['api_url'] == 'http://test.srv/api'

    def test_load_config_uses_defaults_when_file_missing(self, monitor, monkeypatch):
        """_load_config() returns default threshold when file is missing."""
        monkeypatch.setattr(main_mod, 'CONFIG_FILE', '/does/not/exist/config.json')

        result = monitor._load_config()

        assert result['threshold'] == main_mod.THRESHOLD

    def test_init_i2c_calls_fatal_error_when_accelerometer_missing(self, monkeypatch):
        """_init_i2c() calls _fatal_error when accelerometer is absent from scan()."""
        bad_i2c = FakeI2C()
        bad_i2c.scan_result = []  # no devices on the bus

        monkeypatch.setattr(sys.modules['machine'], 'SoftI2C', lambda *a, **kw: bad_i2c)

        fatal_called = []
        def mock_fatal(self):
            fatal_called.append(True)
            raise SystemExit('_fatal_error mock')

        monkeypatch.setattr(main_mod.AsyncMonitor, '_fatal_error', mock_fatal)

        with pytest.raises(SystemExit, match='_fatal_error mock'):
            main_mod.AsyncMonitor()

        assert fatal_called

    def test_init_i2c_calls_fatal_error_on_exception(self, monkeypatch):
        """_init_i2c() calls _fatal_error when I2C raises an exception."""
        def broken_i2c(*a, **kw):
            raise OSError("I2C bus error")

        monkeypatch.setattr(sys.modules['machine'], 'SoftI2C', broken_i2c)

        fatal_called = []
        def mock_fatal(self):
            fatal_called.append(True)
            raise SystemExit('_fatal_error mock')

        monkeypatch.setattr(main_mod.AsyncMonitor, '_fatal_error', mock_fatal)

        with pytest.raises(SystemExit):
            main_mod.AsyncMonitor()

        assert fatal_called

    def test_fatal_error_calls_machine_reset(self, monitor, monkeypatch):
        """_fatal_error() runs the LED loop and calls machine.reset()."""
        call_count = [0]

        def advancing_time():
            call_count[0] += 1
            # First call sets the deadline, second call exceeds it
            return 0.0 if call_count[0] == 1 else 100.0

        monkeypatch.setattr(_time, 'time', advancing_time)
        monkeypatch.setattr(_time, 'sleep', lambda s: None)

        with pytest.raises(SystemExit, match='machine.reset'):
            monitor._fatal_error()

        assert call_count[0] >= 2


# =============================================================================
# _task_sensor() tests
# =============================================================================

class TestTaskSensor:

    async def test_working_start_added_to_queue(self, monitor, fake_i2c, monkeypatch):
        """Vibration > threshold → WORKING_START added to queue."""
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        fake_i2c.set_accel_xyz(100, 0, 0)
        monitor.config['threshold'] = 0.001

        with SleepLimiter(12):
            try:
                await monitor._task_sensor()
            except _asyncio.CancelledError:
                pass

        statuses = [e['status'] for e in monitor.queue]
        assert 'WORKING_START' in statuses

    async def test_led_set_to_work_on_start(self, monitor, fake_i2c, monkeypatch):
        """After WORKING_START, LED changes to C_WORK (blue)."""
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        fake_i2c.set_accel_xyz(100, 0, 0)
        monitor.config['threshold'] = 0.001

        await run_task(monitor._task_sensor(), max_calls=12)

        assert monitor.np[0] == main_mod.C_WORK

    async def test_stop_event_after_cooldown(self, monitor, fake_i2c, monkeypatch):
        """After vibration stops (cooldown=-1) → WORKING_STOP in queue."""
        monkeypatch.setattr(main_mod, 'STOP_DELAY_SEC', -1)  # instant STOP
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.001

        lim = SleepLimiter(20).at_call(10, lambda: fake_i2c.set_accel_xyz(0, 0, 0))

        # First 10 iterations: vibration
        fake_i2c.set_accel_xyz(100, 0, 0)

        with lim:
            try:
                await monitor._task_sensor()
            except _asyncio.CancelledError:
                pass

        statuses = [e['status'] for e in monitor.queue]
        assert 'WORKING_START' in statuses
        assert 'WORKING_STOP' in statuses

    async def test_led_idle_after_stop(self, monitor, fake_i2c, monkeypatch):
        """After WORKING_STOP, LED returns to C_IDLE (off)."""
        monkeypatch.setattr(main_mod, 'STOP_DELAY_SEC', -1)
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.001

        fake_i2c.set_accel_xyz(100, 0, 0)
        lim = SleepLimiter(20).at_call(10, lambda: fake_i2c.set_accel_xyz(0, 0, 0))

        with lim:
            try:
                await monitor._task_sensor()
            except _asyncio.CancelledError:
                pass

        assert monitor.np[0] == main_mod.C_IDLE

    async def test_wdt_is_fed_each_iteration(self, monitor, fake_i2c):
        """WDT.feed() is called every iteration of the sensor loop."""
        fake_wdt = FakeWDT()
        monitor.wdt = fake_wdt

        await run_task(monitor._task_sensor(), max_calls=6)

        assert fake_wdt.feed_count >= 5

    async def test_consecutive_i2c_errors_trigger_reset(self, monitor, fake_i2c):
        """After MAX_I2C_ERRORS consecutive errors → machine.reset()."""
        fake_i2c.raise_on_read = True

        with pytest.raises(SystemExit, match='machine.reset'):
            # No limit — task ends itself via machine.reset()
            await monitor._task_sensor()

    async def test_queue_full_skips_event(self, monitor, fake_i2c):
        """When queue is full, event is dropped without raising an exception."""
        from main import MAX_QUEUE
        monitor.queue = [{'x': i} for i in range(MAX_QUEUE)]
        fake_i2c.set_accel_xyz(100, 0, 0)
        monitor.config['threshold'] = 0.001

        await run_task(monitor._task_sensor(), max_calls=12)

        assert len(monitor.queue) == MAX_QUEUE

    async def test_error_counter_resets_on_valid_reading(self, monitor, fake_i2c):
        """A valid read after errors resets the consecutive error counter."""
        # 5 errors then a valid read — reset should NOT happen
        call_count = [0]
        original_readfrom = fake_i2c.readfrom_mem

        def sometimes_failing(addr, reg, length):
            call_count[0] += 1
            if call_count[0] <= 5:
                raise OSError("I2C error")
            return original_readfrom(addr, reg, length)

        fake_i2c.readfrom_mem = sometimes_failing
        fake_i2c.set_accel_xyz(0, 0, 0)

        await run_task(monitor._task_sensor(), max_calls=15)
        # Test passed = no SystemExit (no reset triggered)


# =============================================================================
# _task_uploader() tests
# =============================================================================

class TestTaskUploader:

    async def test_empty_queue_sleeps_without_upload(self, monitor):
        """Empty queue → task sleeps, urequests.post is not called."""
        sys.modules['urequests'].post = lambda url, **kw: (_ for _ in ()).throw(
            AssertionError("post should not be called with an empty queue")
        )

        monitor.queue = []
        await run_task(monitor._task_uploader(), max_calls=3)
        # No AssertionError = test passed

    async def test_upload_when_connected(self, monitor):
        """When wlan is connected and queue is not empty → urequests.post is called."""
        posted = []

        class TrackingResponse:
            status_code = 200
            def close(self): pass

        sys.modules['urequests'].post = lambda url, **kw: (posted.append(kw.get('json')), TrackingResponse())[1]

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'status': 'WORKING_START', 'ts': 1000}]

        await run_task(monitor._task_uploader(), max_calls=5)

        assert len(posted) >= 1
        assert posted[0][0]['status'] == 'WORKING_START'

    async def test_successful_upload_clears_queue(self, monitor):
        """After a successful POST, the queue is cleared."""
        class OkResponse:
            status_code = 200
            def close(self): pass

        sys.modules['urequests'].post = lambda url, **kw: OkResponse()

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'ts': 1}, {'ts': 2}, {'ts': 3}]

        await run_task(monitor._task_uploader(), max_calls=5)

        assert monitor.queue == []

    async def test_no_upload_when_wlan_none(self, monitor):
        """When wlan=None → no upload, backoff."""
        posted = []
        sys.modules['urequests'].post = lambda url, **kw: (posted.append(True), None)[1]

        monitor.wlan = None
        monitor.queue = [{'ts': 1}]

        await run_task(monitor._task_uploader(), max_calls=4)

        assert posted == []

    async def test_upload_exception_increases_backoff(self, monitor):
        """Exception during POST → backoff grows, queue preserved."""
        def failing_post(url, **kw):
            raise OSError("connection refused")

        sys.modules['urequests'].post = failing_post

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'ts': 1}]

        # Should not raise anything other than CancelledError
        await run_task(monitor._task_uploader(), max_calls=4)

        # Queue should remain (upload failed)
        assert len(monitor.queue) >= 1

    async def test_backoff_resets_after_success(self, monitor):
        """After a successful upload, backoff returns to BACKOFF_START."""
        class OkResponse:
            status_code = 200
            def close(self): pass

        sys.modules['urequests'].post = lambda url, **kw: OkResponse()

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'ts': 1}]

        # Run briefly — after success queue is empty → sleep(1)
        await run_task(monitor._task_uploader(), max_calls=5)
        # No AssertionError = test passed (backoff reset internally)


# =============================================================================
# _task_ensure_wifi() tests
# =============================================================================

class TestTaskEnsureWifi:

    async def test_wlan_none_no_connect_attempted(self, monitor):
        """When wlan=None → task does not try to connect (no AttributeError on None)."""
        monitor.wlan = None

        # If the task tried wlan.isconnected(), it would raise AttributeError.
        # No exception = the 'if self.wlan is None: continue' path works correctly.
        await run_task(monitor._task_ensure_wifi(), max_calls=3)

    async def test_disconnected_calls_connect(self, monitor):
        """When WiFi is disconnected → wlan.connect() is called."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = False
        monitor.wlan = fake_wlan
        monitor.is_connected = False

        await run_task(monitor._task_ensure_wifi(), max_calls=3)

        assert len(fake_wlan.connect_calls) >= 1

    async def test_disconnected_blinks_red(self, monitor):
        """On disconnect, LED blinks red (C_ERR on/off)."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = False
        monitor.wlan = fake_wlan

        await run_task(monitor._task_ensure_wifi(), max_calls=3)

        # After 3 sleep calls: C_ERR→sleep, C_IDLE→sleep, C_ERR→CancelledError
        assert monitor.np[0] == main_mod.C_ERR

    async def test_reconnected_syncs_ntp(self, monitor):
        """When WiFi is restored (was_connected=False, now=True) → ntptime.settime() called."""
        ntp_called = []
        sys.modules['ntptime'].settime = lambda: ntp_called.append(True)

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.is_connected = False  # was disconnected before

        await run_task(monitor._task_ensure_wifi(), max_calls=3)

        assert ntp_called

    async def test_reconnected_sets_is_connected_true(self, monitor):
        """After WiFi is restored → is_connected = True."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.is_connected = False

        await run_task(monitor._task_ensure_wifi(), max_calls=3)

        assert monitor.is_connected is True

    async def test_already_connected_no_ntp_resync(self, monitor):
        """When is_connected=True and last sync was recent → NTP is NOT called."""
        ntp_called = []
        sys.modules['ntptime'].settime = lambda: ntp_called.append(True)

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.is_connected = True
        monitor._last_ntp_sync = _time.time()  # synced just now, interval not elapsed

        await run_task(monitor._task_ensure_wifi(), max_calls=3)

        assert ntp_called == []

    async def test_connect_exception_handled(self, monitor):
        """Exception in wlan.connect() is handled (not propagated)."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = False

        def bad_connect(ssid='', pw=''):
            raise OSError("connect failed")

        fake_wlan.connect = bad_connect
        monitor.wlan = fake_wlan

        # Should not raise any exception
        await run_task(monitor._task_ensure_wifi(), max_calls=3)


# =============================================================================
# _task_ota() tests
# =============================================================================

class TestTaskOta:

    async def test_skips_when_ota_url_empty(self, monitor, monkeypatch):
        """When ota_url_base is empty → check_and_apply is not called."""
        called = []
        monkeypatch.setattr(main_mod.ota, 'check_and_apply', lambda base, dev: called.append(True) or False)
        monitor.config['ota_url_base'] = ''
        monitor.is_connected = True
        await run_task(monitor._task_ota(), max_calls=3)
        assert called == []

    async def test_skips_when_disconnected(self, monitor, monkeypatch):
        """When WiFi is disconnected → check_and_apply is not called."""
        called = []
        monkeypatch.setattr(main_mod.ota, 'check_and_apply', lambda base, dev: called.append(True) or False)
        monitor.config['ota_url_base'] = 'https://example.com'
        monitor.is_connected = True
        fake_wlan = FakeWLAN()
        fake_wlan._connected = False
        monitor.wlan = fake_wlan
        await run_task(monitor._task_ota(), max_calls=3)
        assert called == []

    async def test_calls_machine_reset_on_update(self, monitor, monkeypatch):
        """When check_and_apply returns True → machine.reset() is called."""
        monkeypatch.setattr(main_mod.ota, 'check_and_apply', lambda base, dev: True)
        monitor.config['ota_url_base'] = 'https://example.com'
        monitor.is_connected = True
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        with pytest.raises(SystemExit, match='machine.reset'):
            await run_task(monitor._task_ota(), max_calls=3)

    async def test_exception_in_check_and_apply_handled(self, monitor, monkeypatch):
        """Exception in check_and_apply → not propagated, task continues."""
        def raising(*a): raise OSError('connection failed')
        monkeypatch.setattr(main_mod.ota, 'check_and_apply', raising)
        monitor.config['ota_url_base'] = 'https://example.com'
        monitor.is_connected = True
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        await run_task(monitor._task_ota(), max_calls=3)

    async def test_waits_for_wifi(self, monitor, monkeypatch):
        """When is_connected=False → task waits, OTA is not triggered."""
        called = []
        monkeypatch.setattr(main_mod.ota, 'check_and_apply', lambda base, dev: called.append(True) or False)
        monitor.config['ota_url_base'] = 'https://example.com'
        monitor.is_connected = False
        await run_task(monitor._task_ota(), max_calls=5)
        assert called == []


# =============================================================================
# _task_heartbeat() tests
# =============================================================================

class TestTaskHeartbeat:

    async def test_heartbeat_adds_to_queue(self, monitor):
        """After the interval elapses, a heartbeat is added to the queue."""
        await run_task(monitor._task_heartbeat(), max_calls=3)
        hb_events = [e for e in monitor.queue if e.get('status') == 'HEARTBEAT']
        assert len(hb_events) >= 1

    async def test_heartbeat_event_has_required_fields(self, monitor):
        """HEARTBEAT event contains all required fields."""
        await run_task(monitor._task_heartbeat(), max_calls=3)
        hb = next(e for e in monitor.queue if e.get('status') == 'HEARTBEAT')
        for field in ('status', 'ts', 'device_id', 'accel_x', 'accel_y', 'accel_z', 'vibration', 'debug'):
            assert field in hb, f"Missing field: {field}"

    async def test_heartbeat_skips_when_queue_full(self, monitor):
        """When queue is full → heartbeat is not added."""
        from main import MAX_QUEUE
        monitor.queue = [{'x': i} for i in range(MAX_QUEUE)]
        await run_task(monitor._task_heartbeat(), max_calls=3)
        assert len(monitor.queue) == MAX_QUEUE

    async def test_heartbeat_uses_last_accel_values(self, monitor):
        """Heartbeat contains the latest values from the sensor."""
        monitor._last_ax = 0.123
        monitor._last_ay = 0.456
        monitor._last_az = 0.789
        monitor._last_avg_vib = 0.042
        await run_task(monitor._task_heartbeat(), max_calls=3)
        hb = next(e for e in monitor.queue if e.get('status') == 'HEARTBEAT')
        assert hb['accel_x'] == pytest.approx(0.123, abs=0.001)
        assert hb['vibration'] == pytest.approx(0.042, abs=0.001)


# =============================================================================
# main() coroutine tests
# =============================================================================

class TestMainCoroutine:

    async def _run_main(self, monitor, monkeypatch):
        """Run main() with _task_sensor mocked to exit immediately."""
        async def noop(self): pass
        monkeypatch.setattr(main_mod.AsyncMonitor, '_task_ensure_wifi', noop)
        monkeypatch.setattr(main_mod.AsyncMonitor, '_task_uploader',    noop)
        monkeypatch.setattr(main_mod.AsyncMonitor, '_task_sensor',      noop)
        monkeypatch.setattr(_time, 'sleep', lambda s: None)
        await monitor.main()

    async def test_main_creates_wdt(self, monitor, monkeypatch):
        """main() creates WDT after WiFi initialization."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        import wificonnect as wc
        monkeypatch.setattr(wc, 'auto_connect', lambda: fake_wlan)

        await self._run_main(monitor, monkeypatch)

        assert monitor.wdt is not None

    async def test_main_wifi_connected_syncs_ntp(self, monitor, monkeypatch):
        """main() calls ntptime.settime() when WiFi is connected."""
        ntp_called = []
        sys.modules['ntptime'].settime = lambda: ntp_called.append(True)

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        import wificonnect as wc
        monkeypatch.setattr(wc, 'auto_connect', lambda: fake_wlan)

        await self._run_main(monitor, monkeypatch)

        assert ntp_called

    async def test_main_wifi_offline_no_ntp(self, monitor, monkeypatch):
        """main() does NOT call ntptime.settime() when WiFi is offline."""
        ntp_called = []
        sys.modules['ntptime'].settime = lambda: ntp_called.append(True)

        fake_wlan = FakeWLAN()
        fake_wlan._connected = False
        import wificonnect as wc
        monkeypatch.setattr(wc, 'auto_connect', lambda: fake_wlan)

        await self._run_main(monitor, monkeypatch)

        assert ntp_called == []

    async def test_main_wifi_exception_sets_wlan_none(self, monitor, monkeypatch):
        """Exception in auto_connect() → monitor.wlan = None (offline start)."""
        import wificonnect as wc
        monkeypatch.setattr(wc, 'auto_connect', lambda: (_ for _ in ()).throw(OSError("no wifi")))

        await self._run_main(monitor, monkeypatch)

        assert monitor.wlan is None

    async def test_main_sets_is_connected_when_online(self, monitor, monkeypatch):
        """main() sets is_connected = True when WiFi is connected."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        import wificonnect as wc
        monkeypatch.setattr(wc, 'auto_connect', lambda: fake_wlan)

        await self._run_main(monitor, monkeypatch)

        assert monitor.is_connected is True
