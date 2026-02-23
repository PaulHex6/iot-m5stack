# ota.py — OTA update with crash-safe rollback
# v1.0

import json
import os
import uhashlib
import urequests

VERSION_FILE = 'version.json'
CRASH_COUNT_FILE = 'crash_count.json'
MANAGED_FILES = ['main.py', 'wificonnect.py', 'boot.py', 'ota.py', 'config.json']


def get_current_version():
    """Read current firmware version from version.json, return '0.0' if missing."""
    try:
        with open(VERSION_FILE, 'r') as f:
            return json.load(f).get('version', '0.0')
    except Exception:
        return '0.0'


def _sha256_hex(data):
    """Compute SHA256 hex digest of bytes data."""
    h = uhashlib.sha256(data)
    raw = h.digest()
    return ''.join('%02x' % b for b in raw)


def _backup_files(file_list):
    """Copy each managed file to {file}.bak. Skip files that don't exist."""
    for name in file_list:
        try:
            with open(name, 'rb') as f:
                content = f.read()
            with open(name + '.bak', 'wb') as f:
                f.write(content)
        except OSError:
            pass  # file doesn't exist — nothing to back up


def restore_backups():
    """Restore all .bak files to originals. Used by boot.py for rollback."""
    for name in MANAGED_FILES:
        bak = name + '.bak'
        try:
            with open(bak, 'rb') as f:
                content = f.read()
            with open(name, 'wb') as f:
                f.write(content)
            print('Restored: ' + name)
        except OSError:
            pass  # no backup for this file


def _download_file(url, expected_sha256):
    """Download file from url, verify SHA256. Return bytes or None on failure."""
    try:
        res = urequests.get(url, timeout=30)
        data = res.content
        res.close()
        actual = _sha256_hex(data)
        if actual != expected_sha256:
            print('SHA256 mismatch for ' + url)
            print('  expected: ' + expected_sha256)
            print('  got:      ' + actual)
            return None
        return data
    except Exception as e:
        print('Download failed: ' + str(e))
        return None


def check_and_apply(ota_url_base, device_id):
    """Main OTA flow. Returns True if update applied (caller should reset).

    1. GET manifest — 404/timeout → return False
    2. Compare version — same → return False
    3. Download all files into RAM, verify SHA256
    4. Backup current files
    5. Write new files
    6. Update version.json
    7. Return True
    """
    manifest_url = ota_url_base + '/firmware/' + device_id + '/manifest.json'

    # 1. Fetch manifest
    try:
        res = urequests.get(manifest_url, timeout=15)
        if res.status_code != 200:
            res.close()
            return False
        manifest = json.loads(res.content)
        res.close()
    except Exception:
        return False

    # 2. Compare version
    new_version = manifest.get('version', '0.0')
    current_version = get_current_version()
    if new_version == current_version:
        return False

    print('OTA: update available ' + current_version + ' -> ' + new_version)

    # 3. Download all files into RAM, verify SHA256
    files_data = {}
    file_entries = manifest.get('files', {})
    for filename, info in file_entries.items():
        url = info.get('url', '')
        expected_sha = info.get('sha256', '')
        if not url or not expected_sha:
            print('OTA: missing url/sha256 for ' + filename)
            return False
        data = _download_file(url, expected_sha)
        if data is None:
            print('OTA: aborting — failed to download ' + filename)
            return False
        files_data[filename] = data
        print('OTA: downloaded ' + filename + ' (' + str(len(data)) + ' bytes)')

    # 4. Backup current files
    _backup_files(MANAGED_FILES)
    print('OTA: backups created')

    # 5. Write new files
    for filename, data in files_data.items():
        with open(filename, 'wb') as f:
            f.write(data)
        print('OTA: wrote ' + filename)

    # 6. Update version.json
    with open(VERSION_FILE, 'w') as f:
        json.dump({'version': new_version}, f)
    print('OTA: updated to version ' + new_version)

    return True


def get_crash_count():
    """Read current crash count from crash_count.json. Return 0 if missing."""
    try:
        with open(CRASH_COUNT_FILE, 'r') as f:
            return json.load(f).get('count', 0)
    except Exception:
        return 0


def reset_crash_count():
    """Reset crash count to 0."""
    with open(CRASH_COUNT_FILE, 'w') as f:
        json.dump({'count': 0}, f)
