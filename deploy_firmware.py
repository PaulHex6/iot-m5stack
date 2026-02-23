import hashlib
import json
import os
import sys
import paramiko

# ── Config ────────────────────────────────────────────────────────────────────
# Credentials and paths are read from deploy_config.json (gitignored).
# Copy deploy_config.json.example to deploy_config.json and fill in your values.

def _load_deploy_config():
    """Load deployment config from deploy_config.json if present."""
    try:
        config_path = os.path.join(os.path.dirname(__file__), 'deploy_config.json')
        with open(config_path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}

_cfg = _load_deploy_config()

def _get(key, default=None):
    return _cfg.get(key, default)

HOST       = _get('host')
PORT       = int(_get('port', 22))
USERNAME   = _get('username')
PASSWORD   = _get('password')
REMOTE_DIR = _get('remote_dir')
BASE_URL   = _get('base_url')

DEVICE_ID  = _get('device_id', 'atom-001')
VERSION    = _get('version',   '1.7')
LOCAL_DIR  = _get('local_dir', os.path.dirname(os.path.abspath(__file__)))
FILES      = ["main.py", "wificonnect.py", "boot.py", "ota.py"]

REMOTE_FIRMWARE_DIR = f"{REMOTE_DIR}/firmware/{DEVICE_ID}"
FIRMWARE_BASE_URL   = f"{BASE_URL}/firmware/{DEVICE_ID}"


# ── Helper: SHA256 ────────────────────────────────────────────────────────────
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Helper: ensure remote dirs exist ─────────────────────────────────────────
def sftp_makedirs(sftp, remote_path):
    parts = remote_path.split("/")
    current = ""
    for part in parts:
        if not part:
            current = "/"
            continue
        current = current.rstrip("/") + "/" + part
        try:
            sftp.stat(current)
        except FileNotFoundError:
            print(f"  Creating remote directory: {current}")
            sftp.mkdir(current)


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    if not all([HOST, USERNAME, PASSWORD, REMOTE_DIR, BASE_URL]):
        print("ERROR: deploy_config.json is missing or incomplete.")
        print("       Copy deploy_config.json.example and fill in your values.")
        sys.exit(1)

    print("=" * 60)
    print(f"IoT Firmware Deployment  |  device: {DEVICE_ID}  |  v{VERSION}")
    print("=" * 60)

    # 1. Compute SHA256 for all files
    print("\n[1] Computing SHA256 checksums ...")
    checksums = {}
    for fname in FILES:
        fpath = os.path.join(LOCAL_DIR, fname)
        if not os.path.isfile(fpath):
            print(f"  ERROR: file not found: {fpath}")
            sys.exit(1)
        digest = sha256_file(fpath)
        checksums[fname] = digest
        print(f"  {fname:<20}  {digest}")

    # 2. Connect via SSH/SFTP
    print(f"\n[2] Connecting to {HOST}:{PORT} ...")
    transport = paramiko.Transport((HOST, PORT))
    transport.connect(username=USERNAME, password=PASSWORD)
    sftp = paramiko.SFTPClient.from_transport(transport)
    print("  Connected.")

    # 3. Ensure remote firmware directory exists
    print(f"\n[3] Ensuring remote directory exists: {REMOTE_FIRMWARE_DIR}")
    sftp_makedirs(sftp, REMOTE_FIRMWARE_DIR)
    print("  Directory ready.")

    # 4. Upload firmware files
    print("\n[4] Uploading firmware files ...")
    upload_results = {}
    for fname in FILES:
        local_path  = os.path.join(LOCAL_DIR, fname)
        remote_path = f"{REMOTE_FIRMWARE_DIR}/{fname}"
        try:
            sftp.put(local_path, remote_path)
            upload_results[fname] = "OK"
            print(f"  [OK]   {fname}  ->  {remote_path}")
        except Exception as e:
            upload_results[fname] = f"FAILED: {e}"
            print(f"  [FAIL] {fname}  ->  {e}")

    # 5. Build manifest.json
    print("\n[5] Building manifest.json ...")
    manifest = {
        "version": VERSION,
        "files": {
            fname: {
                "url":    f"{FIRMWARE_BASE_URL}/{fname}",
                "sha256": checksums[fname]
            }
            for fname in FILES
        }
    }
    manifest_json = json.dumps(manifest, indent=2)
    print(manifest_json)

    # 6. Upload manifest.json
    manifest_remote_path = f"{REMOTE_FIRMWARE_DIR}/manifest.json"
    print(f"\n[6] Uploading manifest.json -> {manifest_remote_path} ...")
    try:
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json",
                                         delete=False, encoding="utf-8") as tmp:
            tmp.write(manifest_json)
            tmp_path = tmp.name
        sftp.put(tmp_path, manifest_remote_path)
        os.unlink(tmp_path)
        manifest_upload = "OK"
        print("  [OK]   manifest.json uploaded.")
    except Exception as e:
        manifest_upload = f"FAILED: {e}"
        print(f"  [FAIL] manifest.json -> {e}")

    # 7. Close connection
    sftp.close()
    transport.close()
    print("\n  SFTP connection closed.")

    # 8. Final report
    print("\n" + "=" * 60)
    print("DEPLOYMENT REPORT")
    print("=" * 60)
    print(f"  Device     : {DEVICE_ID}")
    print(f"  Version    : {VERSION}")
    print(f"  Manifest   : {FIRMWARE_BASE_URL}/manifest.json  [{manifest_upload}]")
    print()
    print(f"  {'File':<20}  {'Upload':<8}  SHA256")
    print(f"  {'-'*20}  {'-'*8}  {'-'*64}")
    for fname in FILES:
        status = upload_results.get(fname, "N/A")
        print(f"  {fname:<20}  {status:<8}  {checksums[fname]}")
    print("=" * 60)

    all_ok = all(v == "OK" for v in upload_results.values()) and manifest_upload == "OK"
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
