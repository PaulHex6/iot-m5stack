# wificonnect.py — AP configuration portal, WiFi management and device parameters

import network
import socket
import time
import json
import machine

AP_SSID      = "IOT-SETUP"
AP_PASSWORD  = ""           # Empty = open network (local config only, no internet access)
SECRETS_FILE = "secrets.json"
CONFIG_FILE  = "config.json"
AP_TIMEOUT_S = 300          # 5 minutes to configure, then restart

# Module-level variable — auto_connect() sets it before returning
# Accessible as wificonnect.wlan from main.py
wlan = None


def _build_html(ssid='', password='', api_url='', threshold='', device_id=''):
    """Generate configuration page with current values pre-filled.

    Uses %s instead of f-strings — safe on all MicroPython versions.
    """
    return (
        '<!DOCTYPE html><html><head>'
        '<title>M5Atom Setup</title>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<style>'
        'body{font-family:sans-serif;max-width:400px;margin:2em auto;padding:0 1em}'
        'label{display:block;margin-bottom:12px}'
        'input{width:100%%;box-sizing:border-box;margin-top:4px;padding:4px}'
        'h3{margin:16px 0 4px}'
        '</style>'
        '</head><body>'
        '<h2>M5Atom setup</h2>'
        '<form action="/save" method="post">'
        '<h3>WiFi</h3>'
        '<label>SSID:<input type="text" name="ssid" value="%s"></label>'
        '<label>Password:<input type="password" name="password" value="%s"></label>'
        '<h3>API</h3>'
        '<label>API URL:<input type="text" name="api_url" value="%s"></label>'
        '<label>Vibration threshold (g):<input type="text" name="threshold" value="%s"></label>'
        '<label>Device ID:<input type="text" name="device_id" value="%s"></label>'
        '<br><input type="submit" value="Save and restart">'
        '</form></body></html>'
    ) % (ssid, password, api_url, threshold, device_id)


def url_decode(s):
    """Decode URL-encoded characters (%XX) and + as space."""
    s = s.replace('+', ' ')
    result = []
    i = 0
    while i < len(s):
        if s[i] == '%' and i + 2 < len(s):
            try:
                result.append(chr(int(s[i+1:i+3], 16)))
                i += 3
            except ValueError:
                result.append('%')
                i += 1
        else:
            result.append(s[i])
            i += 1
    return ''.join(result)


def _parse_post_body(body):
    """Parse POST body (application/x-www-form-urlencoded).

    Returns: dict with form fields (values before url_decode).
    Unknown keys are ignored.
    """
    fields = {'ssid': '', 'password': '', 'api_url': '', 'threshold': '', 'device_id': ''}
    for pair in body.split('&'):
        if '=' in pair:
            key, _, val = pair.partition('=')
            if key in fields:
                fields[key] = val
    return fields


def _save_credentials(ssid_raw, password_raw):
    """Decode URL-encoded values and save to secrets.json."""
    data = {
        'wifi_ssid': url_decode(ssid_raw),
        'wifi_pass': url_decode(password_raw),
    }
    with open(SECRETS_FILE, 'w') as f:
        json.dump(data, f)
    print(f"Saved SSID: {data['wifi_ssid']}")


def _save_config(api_url_raw, threshold_raw, device_id_raw):
    """Decode and save API configuration to config.json.

    Skips threshold field if value is not a number.
    Empty fields are not saved.
    """
    data = {}
    url = url_decode(api_url_raw).strip()
    if url:
        data['api_url'] = url
    if threshold_raw.strip():
        try:
            data['threshold'] = float(threshold_raw)
        except ValueError:
            print(f"Invalid threshold: '{threshold_raw}' — skipped")
    did = url_decode(device_id_raw).strip()
    if did:
        data['device_id'] = did
    if data:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(data, f)
        print(f"Saved config: {data}")


def start_ap_server():
    """Start Access Point with configuration form.

    Waits AP_TIMEOUT_S seconds for configuration.
    Calls machine.reset() after configuration or timeout.
    """
    ap = network.WLAN(network.AP_IF)
    ap.active(True)
    time.sleep(1)
    try:
        ap.config(essid=AP_SSID, password=AP_PASSWORD, authmode=0)  # 0 = Open
    except Exception:
        ap.config(essid=AP_SSID)  # fallback for older MicroPython versions

    print(f"AP started: '{AP_SSID}'")
    print("Connect to the network and open: http://192.168.4.1")

    # Read current values for form pre-fill
    _cur_ssid = _cur_password = _cur_api_url = _cur_threshold = _cur_device_id = ''
    try:
        with open(SECRETS_FILE) as f:
            _sec = json.load(f)
            _cur_ssid = _sec.get('wifi_ssid', '')
            _cur_password = _sec.get('wifi_pass', '')
    except Exception:
        pass
    try:
        with open(CONFIG_FILE) as f:
            c = json.load(f)
            _cur_api_url   = c.get('api_url', '')
            _cur_threshold = str(c.get('threshold', ''))
            _cur_device_id = c.get('device_id', '')
    except Exception:
        pass

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('', 80))
    srv.listen(3)
    srv.settimeout(1)  # non-blocking accept so we can check the deadline

    deadline = time.time() + AP_TIMEOUT_S
    while time.time() < deadline:
        try:
            conn, _ = srv.accept()
        except OSError:
            continue  # accept timeout — check deadline and retry

        try:
            conn.settimeout(3.0)
            raw = conn.recv(2048).decode('utf-8', 'ignore')

            if 'POST /save' in raw:
                body = raw.split('\r\n\r\n', 1)[1] if '\r\n\r\n' in raw else ''
                fields = _parse_post_body(body)
                try:
                    _save_credentials(fields['ssid'], fields['password'])
                    _save_config(fields['api_url'], fields['threshold'], fields['device_id'])
                    conn.send(
                        'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n'
                        'Saved. Restarting...'
                    )
                except Exception as e:
                    conn.send('HTTP/1.1 500 Error\r\n\r\nWrite error.')
                    print(f"Write error: {e}")
                finally:
                    conn.close()
                time.sleep(1)
                machine.reset()
            else:
                html = _build_html(_cur_ssid, _cur_password, _cur_api_url, _cur_threshold, _cur_device_id)
                conn.sendall(
                    'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\r\n'
                    + html
                )
                conn.close()

        except Exception:
            pass  # broken browser connection — ignore

    # Timeout — restart instead of hanging forever
    print(f"AP configuration timeout ({AP_TIMEOUT_S}s) — restarting")
    machine.reset()


def auto_connect():
    """Connect to WiFi based on secrets.json.

    If the file is missing or the connection fails, starts the AP portal
    (start_ap_server), which ends with machine.reset().

    Always returns a wlan object (even when offline) — never None.
    wlan is also stored as a module attribute (wificonnect.wlan).
    """
    global wlan
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)

    # Read credentials
    try:
        with open(SECRETS_FILE, 'r') as f:
            creds = json.load(f)
        ssid     = creds.get('wifi_ssid', '')
        password = creds.get('wifi_pass', '')
        if not ssid:
            raise ValueError("Empty SSID in file")
        print(f"SSID: {ssid}")
    except Exception as e:
        print(f"No credentials ({e}) — AP configuration mode")
        start_ap_server()   # calls machine.reset() after config or timeout
        return wlan

    # Connection attempt (max 15s)
    if not wlan.isconnected():
        print(f"Connecting to: {ssid}...")
        wlan.connect(ssid, password)
        for _ in range(15):
            if wlan.isconnected():
                break
            time.sleep(1)

    if wlan.isconnected():
        print(f"WiFi OK — IP: {wlan.ifconfig()[0]}")
    else:
        print("WiFi unavailable — starting in offline mode")

    return wlan  # always returns wlan, even when not connected
