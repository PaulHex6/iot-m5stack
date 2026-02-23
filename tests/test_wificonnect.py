# test_wificonnect.py — wificonnect module tests
#
# Coverage:
#   - url_decode()        : plain chars, %XX, + as space, malformed sequences
#   - _parse_post_body()  : valid pairs, missing fields, empty values
#   - _save_credentials() : URL-encoded values decoded on save
#   - auto_connect()      : success, offline, missing credentials file

import sys
import os
import json
import pytest

# conftest.py does NOT mock wificonnect — the real module is imported directly.
# Its dependencies (network, socket, machine) are mocked by conftest.py.
import wificonnect


# =============================================================================
# url_decode() tests
# =============================================================================

class TestUrlDecode:

    def test_plain_string_unchanged(self):
        assert wificonnect.url_decode('hello') == 'hello'

    def test_plus_becomes_space(self):
        assert wificonnect.url_decode('hello+world') == 'hello world'

    def test_percent_encoded_basic(self):
        """Single-byte special characters encoded as %XX.
        Note: url_decode decodes byte by byte (chr(int(XX,16))).
        This is correct behaviour for ASCII and Latin-1 on MicroPython.
        Multi-byte UTF-8 (%C3%A9 = é) are outside the scope of this function.
        """
        assert wificonnect.url_decode('100%25') == '100%'
        assert wificonnect.url_decode('hello%20world') == 'hello world'
        assert wificonnect.url_decode('%41%42%43') == 'ABC'  # %41=A, %42=B, %43=C

    def test_percent_encoded_at_sign(self):
        assert wificonnect.url_decode('user%40domain.com') == 'user@domain.com'

    def test_percent_encoded_slash(self):
        assert wificonnect.url_decode('path%2Fto') == 'path/to'

    def test_percent_encoded_exclamation(self):
        assert wificonnect.url_decode('hello%21') == 'hello!'

    def test_mixed_encoding(self):
        """Mix of plain characters, + and %XX."""
        result = wificonnect.url_decode('my+wifi%21+network%23')
        assert result == 'my wifi! network#'

    def test_malformed_percent_at_end(self):
        """Incomplete % sequence at the end → % kept as literal."""
        result = wificonnect.url_decode('test%')
        assert '%' in result  # does not raise

    def test_malformed_percent_one_char(self):
        """% followed by one character (instead of two) → % kept as literal."""
        result = wificonnect.url_decode('test%2')
        assert not result.endswith('\x02')  # not misinterpreted

    def test_malformed_percent_non_hex(self):
        """% followed by non-hex characters → % kept as literal."""
        result = wificonnect.url_decode('test%ZZ')
        assert 'test' in result  # does not raise

    def test_empty_string(self):
        assert wificonnect.url_decode('') == ''

    def test_only_plus(self):
        assert wificonnect.url_decode('+') == ' '

    def test_latin1_percent_encoded(self):
        """Latin-1 characters (single-byte) decoded correctly.
        Multi-byte UTF-8 (e.g. Polish 'ą' = %C4%85) would require
        additional handling — outside the scope of this function on MicroPython.
        """
        # %E9 = chr(0xE9) = 'é' in Latin-1 (single byte)
        assert wificonnect.url_decode('%E9') == chr(0xE9)
        # %F3 = chr(0xF3) = 'ó' in Latin-1
        assert wificonnect.url_decode('%F3') == chr(0xF3)


# =============================================================================
# _parse_post_body() tests
# =============================================================================

class TestParsePostBody:

    def test_basic_ssid_and_password(self):
        body = 'ssid=MyNetwork&password=secret123'
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == 'MyNetwork'
        assert fields['password'] == 'secret123'

    def test_parses_api_fields(self):
        """Fields api_url, threshold and device_id are parsed."""
        body = 'ssid=Net&password=Pass&api_url=http%3A%2F%2Fsrv%2Fapi&threshold=0.05&device_id=atom-002'
        fields = wificonnect._parse_post_body(body)
        assert fields['api_url'] == 'http%3A%2F%2Fsrv%2Fapi'  # raw, not url-decoded yet
        assert fields['threshold'] == '0.05'
        assert fields['device_id'] == 'atom-002'

    def test_encoded_values_returned_raw(self):
        """_parse_post_body returns raw (not yet decoded) values."""
        body = 'ssid=My%20Network&password=p%40ss'
        fields = wificonnect._parse_post_body(body)
        # Raw — url_decode is called in _save_credentials/_save_config, not here
        assert fields['ssid'] == 'My%20Network'
        assert fields['password'] == 'p%40ss'

    def test_missing_password_returns_empty(self):
        body = 'ssid=OnlySSID'
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == 'OnlySSID'
        assert fields['password'] == ''

    def test_missing_ssid_returns_empty(self):
        body = 'password=OnlyPass'
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == ''
        assert fields['password'] == 'OnlyPass'

    def test_empty_body(self):
        fields = wificonnect._parse_post_body('')
        assert fields['ssid'] == ''
        assert fields['password'] == ''

    def test_unknown_fields_ignored(self):
        """Unknown form fields are ignored."""
        body = 'ssid=Net&password=Pass&unknown_field=ignored'
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == 'Net'
        assert fields['password'] == 'Pass'
        assert 'unknown_field' not in fields

    def test_empty_values(self):
        body = 'ssid=&password='
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == ''
        assert fields['password'] == ''

    def test_value_with_equals_sign(self):
        """Password contains an = sign (e.g. base64)."""
        body = 'ssid=Net&password=abc=def'
        fields = wificonnect._parse_post_body(body)
        assert fields['ssid'] == 'Net'
        assert fields['password'] == 'abc=def'


# =============================================================================
# _save_credentials() tests with a temporary file
# =============================================================================

class TestSaveCredentials:

    def test_saves_decoded_credentials(self, tmp_path, monkeypatch):
        """Credentials are URL-decoded before being saved to file."""
        fake_path = str(tmp_path / 'secrets.json')
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', fake_path)

        wificonnect._save_credentials('My%20Network', 'p%40ss123')

        with open(fake_path) as f:
            data = json.load(f)

        assert data['wifi_ssid'] == 'My Network'
        assert data['wifi_pass'] == 'p@ss123'

    def test_saves_plain_credentials(self, tmp_path, monkeypatch):
        """Credentials without encoding are saved literally."""
        fake_path = str(tmp_path / 'secrets.json')
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', fake_path)

        wificonnect._save_credentials('HomeWifi', 'password123')

        with open(fake_path) as f:
            data = json.load(f)

        assert data['wifi_ssid'] == 'HomeWifi'
        assert data['wifi_pass'] == 'password123'


# =============================================================================
# _save_config() tests
# =============================================================================

class TestSaveConfig:

    def test_saves_api_url_and_threshold(self, tmp_path, monkeypatch):
        """_save_config() saves api_url and threshold to config.json."""
        fake_path = str(tmp_path / 'config.json')
        monkeypatch.setattr(wificonnect, 'CONFIG_FILE', fake_path)

        wificonnect._save_config('http%3A%2F%2Fsrv%2Fapi', '0.05', 'atom-002')

        with open(fake_path) as f:
            data = json.load(f)

        assert data['api_url'] == 'http://srv/api'
        assert data['threshold'] == 0.05
        assert data['device_id'] == 'atom-002'

    def test_invalid_threshold_skipped(self, tmp_path, monkeypatch):
        """Invalid threshold value is skipped (key absent from saved file)."""
        fake_path = str(tmp_path / 'config.json')
        monkeypatch.setattr(wificonnect, 'CONFIG_FILE', fake_path)

        wificonnect._save_config('http://srv/api', 'not-a-number', 'atom-001')

        with open(fake_path) as f:
            data = json.load(f)

        assert 'threshold' not in data
        assert data['api_url'] == 'http://srv/api'

    def test_empty_fields_not_saved(self, tmp_path, monkeypatch):
        """Empty fields are not written to config.json."""
        fake_path = str(tmp_path / 'config.json')
        monkeypatch.setattr(wificonnect, 'CONFIG_FILE', fake_path)

        wificonnect._save_config('http://srv/api', '', '')

        with open(fake_path) as f:
            data = json.load(f)

        assert 'threshold' not in data
        assert 'device_id' not in data
        assert data['api_url'] == 'http://srv/api'

    def test_all_empty_does_not_create_file(self, tmp_path, monkeypatch):
        """All fields empty → file is not created."""
        fake_path = str(tmp_path / 'config.json')
        monkeypatch.setattr(wificonnect, 'CONFIG_FILE', fake_path)

        wificonnect._save_config('', '', '')

        assert not os.path.exists(fake_path)


# =============================================================================
# auto_connect() tests
# =============================================================================

class TestAutoConnect:

    def test_returns_wlan_object_on_success(self, tmp_path, monkeypatch):
        """auto_connect() returns a wlan object after a successful connection."""
        secrets = tmp_path / 'secrets.json'
        secrets.write_text(json.dumps({'wifi_ssid': 'TestSSID', 'wifi_pass': 'TestPass'}))
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', str(secrets))

        from conftest import FakeWLAN

        class ConnectedWLAN(FakeWLAN):
            def connect(self, ssid='', pw=''):
                self._connected = True

        monkeypatch.setattr(wificonnect.network, 'WLAN', lambda mode: ConnectedWLAN(mode))

        result = wificonnect.auto_connect()
        assert result is not None
        assert result.isconnected() is True

    def test_returns_wlan_when_offline(self, tmp_path, monkeypatch):
        """auto_connect() returns wlan even when connection fails (offline mode)."""
        secrets = tmp_path / 'secrets.json'
        secrets.write_text(json.dumps({'wifi_ssid': 'TestSSID', 'wifi_pass': 'bad'}))
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', str(secrets))

        from conftest import FakeWLAN
        # WLAN never connects (isconnected() always False)
        monkeypatch.setattr(wificonnect.network, 'WLAN', lambda mode: FakeWLAN(mode))
        # Skip sleep to keep the test fast (15-iteration loop without waiting)
        monkeypatch.setattr(wificonnect.time, 'sleep', lambda s: None)

        result = wificonnect.auto_connect()
        assert result is not None  # never returns None

    def test_wlan_module_attribute_set(self, tmp_path, monkeypatch):
        """After auto_connect(), wificonnect.wlan is set (not None)."""
        secrets = tmp_path / 'secrets.json'
        secrets.write_text(json.dumps({'wifi_ssid': 'Net', 'wifi_pass': 'pass'}))
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', str(secrets))

        from conftest import FakeWLAN
        monkeypatch.setattr(wificonnect.network, 'WLAN', lambda mode: FakeWLAN(mode))
        monkeypatch.setattr(wificonnect.time, 'sleep', lambda s: None)

        wificonnect.auto_connect()
        assert wificonnect.wlan is not None

    def test_no_credentials_file_calls_ap_mode(self, tmp_path, monkeypatch):
        """Missing secrets.json → AP mode is started (start_ap_server called)."""
        nonexistent = str(tmp_path / 'nonexistent.json')
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', nonexistent)

        ap_called = []
        monkeypatch.setattr(wificonnect, 'start_ap_server', lambda: ap_called.append(True))

        from conftest import FakeWLAN
        monkeypatch.setattr(wificonnect.network, 'WLAN', lambda mode: FakeWLAN(mode))

        wificonnect.auto_connect()
        assert ap_called == [True]

    def test_empty_ssid_calls_ap_mode(self, tmp_path, monkeypatch):
        """File exists but SSID is empty → AP mode."""
        secrets = tmp_path / 'secrets.json'
        secrets.write_text(json.dumps({'wifi_ssid': '', 'wifi_pass': 'pass'}))
        monkeypatch.setattr(wificonnect, 'SECRETS_FILE', str(secrets))

        ap_called = []
        monkeypatch.setattr(wificonnect, 'start_ap_server', lambda: ap_called.append(True))

        from conftest import FakeWLAN
        monkeypatch.setattr(wificonnect.network, 'WLAN', lambda mode: FakeWLAN(mode))

        wificonnect.auto_connect()
        assert ap_called == [True]
