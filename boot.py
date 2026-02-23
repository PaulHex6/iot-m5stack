# boot.py — crash counter + rollback protection
# Runs before main.py on every boot/wake
#
# If crash_count >= 5: restore .bak files and reboot into known-good firmware.
# Otherwise: increment counter and continue to main.py.
# Counter is reset by main.py after first successful HTTP upload.

import time
import json
import machine

CRASH_COUNT_FILE = 'crash_count.json'
MAX_CRASHES = 5

# Delay protects against fast crash loops (gives USB/serial time to connect)
time.sleep(2)

# Read current crash count
count = 0
try:
    with open(CRASH_COUNT_FILE, 'r') as f:
        count = json.load(f).get('count', 0)
except Exception:
    pass

if count >= MAX_CRASHES:
    print('boot.py: ' + str(count) + ' crashes — rolling back to .bak files')
    # Import ota only when needed (rollback path)
    try:
        import ota
        ota.restore_backups()
    except Exception as e:
        print('boot.py: rollback error: ' + str(e))
    # Reset counter
    with open(CRASH_COUNT_FILE, 'w') as f:
        json.dump({'count': 0}, f)
    machine.reset()
else:
    # Increment crash counter (will be reset after successful upload in main.py)
    count += 1
    with open(CRASH_COUNT_FILE, 'w') as f:
        json.dump({'count': count}, f)

# Continue to main.py (MicroPython auto-runs it)
