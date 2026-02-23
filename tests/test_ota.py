# test_ota.py — tests for OTA update module and debug metadata
#
# Coverage:
#   - get_current_version()    : reads version.json, handles missing file
#   - _sha256_hex()            : correct SHA256 computation
#   - _backup_files()          : creates .bak copies, handles missing files
#   - restore_backups()        : restores .bak files to originals
#   - _download_file()         : download + SHA256 verify, mismatch, failure
#   - check_and_apply()        : full OTA flow, 404, same version, download failure
#   - get_crash_count()        : reads crash_count.json, handles missing
#   - reset_crash_count()      : writes count=0
#   - _debug_payload()         : collects all debug fields
#   - _task_uploader() crash reset : first successful upload resets crash count

import sys
import os
import json
import hashlib
import pytest

import ota as ota_mod
import main as main_mod
from conftest import FakeWLAN


# =============================================================================
# OTA helper functions
# =============================================================================

class TestGetCurrentVersion:

    def test_reads_version_from_file(self, tmp_path, monkeypatch):
        vf = tmp_path / 'version.json'
        vf.write_text(json.dumps({'version': '1.2'}))
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', str(vf))
        assert ota_mod.get_current_version() == '1.2'

    def test_returns_0_0_when_file_missing(self, monkeypatch):
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', '/no/such/file.json')
        assert ota_mod.get_current_version() == '0.0'

    def test_returns_0_0_when_key_missing(self, tmp_path, monkeypatch):
        vf = tmp_path / 'version.json'
        vf.write_text('{}')
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', str(vf))
        assert ota_mod.get_current_version() == '0.0'


class TestSha256Hex:

    def test_known_hash(self):
        data = b'hello world'
        expected = hashlib.sha256(data).hexdigest()
        assert ota_mod._sha256_hex(data) == expected

    def test_empty_data(self):
        expected = hashlib.sha256(b'').hexdigest()
        assert ota_mod._sha256_hex(b'') == expected


class TestBackupFiles:

    def test_creates_bak_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / 'main.py').write_text('# main code')
        ota_mod._backup_files(['main.py'])
        assert (tmp_path / 'main.py.bak').read_text() == '# main code'

    def test_skips_missing_files(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        # Should not raise
        ota_mod._backup_files(['nonexistent.py'])
        assert not (tmp_path / 'nonexistent.py.bak').exists()


class TestRestoreBackups:

    def test_restores_bak_to_original(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(ota_mod, 'MANAGED_FILES', ['test.py'])
        (tmp_path / 'test.py').write_text('new broken code')
        (tmp_path / 'test.py.bak').write_text('old working code')
        ota_mod.restore_backups()
        assert (tmp_path / 'test.py').read_text() == 'old working code'

    def test_skips_missing_bak(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(ota_mod, 'MANAGED_FILES', ['test.py'])
        (tmp_path / 'test.py').write_text('current code')
        # No .bak file — should not raise
        ota_mod.restore_backups()
        assert (tmp_path / 'test.py').read_text() == 'current code'


class TestDownloadFile:

    def test_successful_download_with_matching_sha(self, monkeypatch):
        data = b'file content here'
        expected_sha = hashlib.sha256(data).hexdigest()

        class FakeResp:
            content = data
            status_code = 200
            def close(self): pass

        monkeypatch.setattr(sys.modules['urequests'], 'get', lambda url, **kw: FakeResp())
        result = ota_mod._download_file('http://example.com/file.py', expected_sha)
        assert result == data

    def test_sha_mismatch_returns_none(self, monkeypatch):
        class FakeResp:
            content = b'actual data'
            status_code = 200
            def close(self): pass

        monkeypatch.setattr(sys.modules['urequests'], 'get', lambda url, **kw: FakeResp())
        result = ota_mod._download_file('http://example.com/file.py', 'wrong_sha256')
        assert result is None

    def test_network_error_returns_none(self, monkeypatch):
        def failing_get(url, **kw):
            raise OSError('no network')

        monkeypatch.setattr(sys.modules['urequests'], 'get', failing_get)
        result = ota_mod._download_file('http://example.com/file.py', 'abc123')
        assert result is None


class TestCrashCount:

    def test_get_crash_count_reads_file(self, tmp_path, monkeypatch):
        cf = tmp_path / 'crash_count.json'
        cf.write_text(json.dumps({'count': 3}))
        monkeypatch.setattr(ota_mod, 'CRASH_COUNT_FILE', str(cf))
        assert ota_mod.get_crash_count() == 3

    def test_get_crash_count_returns_0_when_missing(self, monkeypatch):
        monkeypatch.setattr(ota_mod, 'CRASH_COUNT_FILE', '/no/such/crash.json')
        assert ota_mod.get_crash_count() == 0

    def test_reset_crash_count(self, tmp_path, monkeypatch):
        cf = tmp_path / 'crash_count.json'
        cf.write_text(json.dumps({'count': 5}))
        monkeypatch.setattr(ota_mod, 'CRASH_COUNT_FILE', str(cf))
        ota_mod.reset_crash_count()
        assert json.loads(cf.read_text())['count'] == 0


class TestCheckAndApply:

    def test_returns_false_on_404(self, monkeypatch):
        class NotFoundResp:
            status_code = 404
            content = b''
            def close(self): pass

        monkeypatch.setattr(sys.modules['urequests'], 'get', lambda url, **kw: NotFoundResp())
        assert ota_mod.check_and_apply('http://example.com', 'atom-001') is False

    def test_returns_false_on_network_error(self, monkeypatch):
        def failing_get(url, **kw):
            raise OSError('no network')

        monkeypatch.setattr(sys.modules['urequests'], 'get', failing_get)
        assert ota_mod.check_and_apply('http://example.com', 'atom-001') is False

    def test_returns_false_when_version_same(self, tmp_path, monkeypatch):
        vf = tmp_path / 'version.json'
        vf.write_text(json.dumps({'version': '0.8'}))
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', str(vf))

        manifest = json.dumps({'version': '0.8', 'files': {}})

        class OkResp:
            status_code = 200
            content = manifest.encode()
            def close(self): pass

        monkeypatch.setattr(sys.modules['urequests'], 'get', lambda url, **kw: OkResp())
        assert ota_mod.check_and_apply('http://example.com', 'atom-001') is False

    def test_full_successful_update(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        vf = tmp_path / 'version.json'
        vf.write_text(json.dumps({'version': '0.7'}))
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', str(vf))

        # Create a current file to be backed up
        (tmp_path / 'main.py').write_text('old main')

        new_content = b'# new main.py content'
        sha = hashlib.sha256(new_content).hexdigest()

        manifest = {
            'version': '0.9',
            'files': {
                'main.py': {
                    'url': 'http://example.com/main.py',
                    'sha256': sha,
                }
            }
        }

        call_count = [0]

        def mock_get(url, **kw):
            call_count[0] += 1

            class Resp:
                status_code = 200
                def close(self): pass

            if 'manifest.json' in url:
                Resp.content = json.dumps(manifest).encode()
            else:
                Resp.content = new_content
            return Resp()

        monkeypatch.setattr(sys.modules['urequests'], 'get', mock_get)
        monkeypatch.setattr(ota_mod, 'MANAGED_FILES', ['main.py'])

        result = ota_mod.check_and_apply('http://example.com', 'atom-001')

        assert result is True
        assert (tmp_path / 'main.py').read_bytes() == new_content
        assert (tmp_path / 'main.py.bak').read_text() == 'old main'
        assert json.loads(vf.read_text())['version'] == '0.9'

    def test_aborts_on_download_failure(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        vf = tmp_path / 'version.json'
        vf.write_text(json.dumps({'version': '0.7'}))
        monkeypatch.setattr(ota_mod, 'VERSION_FILE', str(vf))

        manifest = {
            'version': '0.9',
            'files': {
                'main.py': {
                    'url': 'http://example.com/main.py',
                    'sha256': 'wrong_hash',
                }
            }
        }

        def mock_get(url, **kw):
            class Resp:
                status_code = 200
                content = b'some data'
                def close(self): pass

            if 'manifest.json' in url:
                Resp.content = json.dumps(manifest).encode()
            return Resp()

        monkeypatch.setattr(sys.modules['urequests'], 'get', mock_get)

        result = ota_mod.check_and_apply('http://example.com', 'atom-001')
        assert result is False


# =============================================================================
# Debug metadata (_debug_payload)
# =============================================================================

class TestBuildDebug:

    def test_build_debug_contains_all_keys(self, monitor):
        """_debug_payload() returns dict with all expected keys."""
        debug = monitor._debug_payload()
        assert 'uptime_sec' in debug
        assert 'mem_free' in debug
        assert 'queue_depth' in debug
        assert 'i2c_errors' in debug
        assert 'firmware' in debug
        assert 'crash_count' in debug

    def test_build_debug_fw_version(self, monitor):
        """firmware key matches FW_VERSION constant."""
        debug = monitor._debug_payload()
        assert debug['firmware'] == main_mod.FW_VERSION

    def test_build_debug_uptime(self, monitor, monkeypatch):
        """uptime_sec key reflects time since boot."""
        import time as _time
        monitor._boot_time = 1000
        monkeypatch.setattr(_time, 'time', lambda: 1060)
        debug = monitor._debug_payload()
        assert debug['uptime_sec'] == 60

    def test_build_debug_queue_depth(self, monitor):
        """queue_depth key reflects current queue length."""
        monitor.queue = [1, 2, 3]
        debug = monitor._debug_payload()
        assert debug['queue_depth'] == 3

    def test_build_debug_i2c_errors(self, monitor):
        """i2c_errors key reflects cumulative I2C error count."""
        monitor._i2c_error_count = 7
        debug = monitor._debug_payload()
        assert debug['i2c_errors'] == 7

    def test_build_debug_rssi_when_connected(self, monitor):
        """rssi included when WiFi connected."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        fake_wlan._rssi = -62
        monitor.wlan = fake_wlan
        debug = monitor._debug_payload()
        assert debug['rssi'] == -62

    def test_build_debug_no_rssi_when_disconnected(self, monitor):
        """rssi omitted when WiFi disconnected."""
        fake_wlan = FakeWLAN()
        fake_wlan._connected = False
        monitor.wlan = fake_wlan
        debug = monitor._debug_payload()
        assert 'rssi' not in debug

    def test_build_debug_no_rssi_when_wlan_none(self, monitor):
        """rssi omitted when wlan is None."""
        monitor.wlan = None
        debug = monitor._debug_payload()
        assert 'rssi' not in debug


# =============================================================================
# Event enrichment in _task_sensor
# =============================================================================

class TestEventEnrichment:

    async def test_start_event_has_debug_dict(self, monitor, fake_i2c, monkeypatch):
        """WORKING_START event contains debug metadata."""
        import asyncio as _asyncio
        from test_async_tasks import SleepLimiter

        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        fake_i2c.set_accel_xyz(100, 0, 0)
        monitor.config['threshold'] = 0.001

        with SleepLimiter(12):
            try:
                await monitor._task_sensor()
            except _asyncio.CancelledError:
                pass

        start_events = [e for e in monitor.queue if e.get('status') == 'WORKING_START']
        assert len(start_events) >= 1
        assert 'debug' in start_events[0]
        assert 'firmware' in start_events[0]['debug']


# =============================================================================
# Crash count reset on first successful upload
# =============================================================================

class TestUploadCrashReset:

    async def test_first_upload_resets_crash_count(self, monitor, tmp_path, monkeypatch):
        """First successful HTTP 200 resets crash count."""
        import asyncio as _asyncio
        from test_async_tasks import SleepLimiter

        cf = tmp_path / 'crash_count.json'
        cf.write_text(json.dumps({'count': 3}))
        monkeypatch.setattr(ota_mod, 'CRASH_COUNT_FILE', str(cf))

        class OkResponse:
            status_code = 200
            def close(self): pass

        sys.modules['urequests'].post = lambda url, **kw: OkResponse()

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'status': 'WORKING_START', 'ts': 1000}]
        monitor._upload_confirmed = False

        with SleepLimiter(5):
            try:
                await monitor._task_uploader()
            except _asyncio.CancelledError:
                pass

        assert monitor._upload_confirmed is True
        assert json.loads(cf.read_text())['count'] == 0

    async def test_second_upload_does_not_reset_again(self, monitor, tmp_path, monkeypatch):
        """Subsequent uploads don't write crash_count.json again."""
        import asyncio as _asyncio
        from test_async_tasks import SleepLimiter

        cf = tmp_path / 'crash_count.json'
        cf.write_text(json.dumps({'count': 0}))
        monkeypatch.setattr(ota_mod, 'CRASH_COUNT_FILE', str(cf))

        write_calls = []
        original_reset = ota_mod.reset_crash_count

        def tracking_reset():
            write_calls.append(True)
            original_reset()

        monkeypatch.setattr(ota_mod, 'reset_crash_count', tracking_reset)

        class OkResponse:
            status_code = 200
            def close(self): pass

        sys.modules['urequests'].post = lambda url, **kw: OkResponse()

        fake_wlan = FakeWLAN()
        fake_wlan._connected = True
        monitor.wlan = fake_wlan
        monitor.queue = [{'ts': 1}, {'ts': 2}]
        monitor._upload_confirmed = True  # already confirmed

        with SleepLimiter(5):
            try:
                await monitor._task_uploader()
            except _asyncio.CancelledError:
                pass

        assert write_calls == []  # should not have called reset again
