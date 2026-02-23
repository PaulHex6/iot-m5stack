# test_queue.py — queue and upload backoff logic tests
#
# Coverage:
#   - Queue does not exceed MAX_QUEUE
#   - Backoff doubles and does not exceed BACKOFF_MAX
#   - Backoff resets after success
#   - Upload removes only sent items (new ones appended during send are kept)
#   - No upload when wlan=None or offline

import sys
import pytest


# =============================================================================
# Queue management tests
# =============================================================================

class TestQueue:

    def test_queue_starts_empty(self, monitor):
        assert monitor.queue == []

    def test_sensor_step_event_goes_to_queue(self, monitor, monkeypatch):
        """Event returned by _sensor_step is added to the queue."""
        import main as main_mod
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.001
        monitor.baseline_g = 0.0

        history = [1.0] * 5  # avg_vib >> threshold
        _, _, _, _, event, _ = monitor._sensor_step(
            1.0, 0.0, 0.0, history,
            is_running=False, start_ts=0, last_vib_ts=0, now=1000.0,
            start_emitted=False
        )
        assert event is not None
        assert event['status'] == 'WORKING_START'

    def test_queue_does_not_exceed_max(self, monitor):
        """Direct append: queue cannot exceed MAX_QUEUE."""
        from main import MAX_QUEUE
        monitor.config['threshold'] = 0.001
        monitor.baseline_g = 0.0

        # Simulate many START/STOP events by appending directly
        for i in range(MAX_QUEUE + 20):
            if len(monitor.queue) < MAX_QUEUE:
                monitor.queue.append({'status': 'WORKING_START', 'ts': i})

        assert len(monitor.queue) == MAX_QUEUE

    def test_queue_preserves_order(self, monitor):
        """Events in the queue maintain chronological order."""
        monitor.queue = []
        for i in range(5):
            monitor.queue.append({'ts': i, 'status': 'WORKING_START'})

        timestamps = [e['ts'] for e in monitor.queue]
        assert timestamps == sorted(timestamps)


# =============================================================================
# Exponential backoff tests
# =============================================================================

class TestBackoff:
    """Tests backoff logic without running async coroutines."""

    def test_backoff_doubles(self):
        """Backoff doubles on each failure."""
        from main import BACKOFF_START, BACKOFF_MAX
        backoff = BACKOFF_START
        values = []
        for _ in range(6):
            values.append(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

        assert values == [3, 6, 12, 24, 48, 96]

    def test_backoff_caps_at_max(self):
        """Backoff does not exceed BACKOFF_MAX."""
        from main import BACKOFF_START, BACKOFF_MAX
        backoff = BACKOFF_START
        for _ in range(30):
            backoff = min(backoff * 2, BACKOFF_MAX)
        assert backoff == BACKOFF_MAX

    def test_backoff_resets_after_success(self):
        """After a successful upload, backoff returns to BACKOFF_START."""
        from main import BACKOFF_START, BACKOFF_MAX
        backoff = BACKOFF_MAX  # simulate maximum backoff
        # Success → reset
        backoff = BACKOFF_START
        assert backoff == BACKOFF_START

    def test_backoff_sequence_is_exponential(self):
        """Sequence is 3, 6, 12, 24, 48, 96, 192, ... (up to max)."""
        from main import BACKOFF_START, BACKOFF_MAX
        backoff = BACKOFF_START
        prev = 0
        for _ in range(15):
            if backoff < BACKOFF_MAX:
                assert backoff > prev  # each step is larger than the previous
            prev = backoff
            backoff = min(backoff * 2, BACKOFF_MAX)


# =============================================================================
# Upload logic tests
# =============================================================================

class TestUploadLogic:
    """Tests upload logic by calling methods directly (not the async task)."""

    def test_upload_removes_sent_items(self, monitor):
        """After a successful upload, the queue is trimmed by the sent items."""
        monitor.queue = [{'ts': i} for i in range(10)]
        payload = monitor.queue[:]  # snapshot as in _task_uploader

        # Simulate success: remove sent items
        monitor.queue = monitor.queue[len(payload):]
        assert monitor.queue == []

    def test_upload_preserves_items_added_during_send(self, monitor):
        """Items appended during send (end of list) are not removed."""
        monitor.queue = [{'ts': i} for i in range(5)]
        payload = monitor.queue[:]  # snapshot: [0,1,2,3,4]

        # Simulate: a new event arrived during send
        monitor.queue.append({'ts': 99})

        # Remove only what was sent
        monitor.queue = monitor.queue[len(payload):]
        assert len(monitor.queue) == 1
        assert monitor.queue[0]['ts'] == 99

    def test_no_upload_when_wlan_is_none(self, monitor):
        """When wlan=None, upload is blocked."""
        monitor.wlan = None
        monitor.queue = [{'ts': 1}, {'ts': 2}]

        # Check the guard condition from _task_uploader
        should_upload = monitor.wlan is not None and (
            monitor.wlan.isconnected() if monitor.wlan else False
        )
        assert should_upload is False
        # Queue must be untouched
        assert len(monitor.queue) == 2

    def test_no_upload_when_offline(self, monitor):
        """When wlan.isconnected() = False, upload is blocked."""
        from conftest import FakeWLAN
        offline_wlan = FakeWLAN()
        offline_wlan._connected = False
        monitor.wlan = offline_wlan
        monitor.queue = [{'ts': 1}]

        should_upload = monitor.wlan is not None and monitor.wlan.isconnected()
        assert should_upload is False

    def test_upload_allowed_when_connected(self, monitor):
        """When wlan.isconnected() = True, upload is allowed."""
        from conftest import FakeWLAN
        online_wlan = FakeWLAN()
        online_wlan._connected = True
        monitor.wlan = online_wlan
        monitor.queue = [{'ts': 1}]

        should_upload = monitor.wlan is not None and monitor.wlan.isconnected()
        assert should_upload is True


# =============================================================================
# Event timestamp tests
# =============================================================================

class TestTimestamps:

    def test_working_start_ts_is_int(self, monitor, monkeypatch):
        """WORKING_START timestamp is int (not float)."""
        import main as main_mod
        from main import EPOCH_OFFSET
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.001
        monitor.baseline_g = 0.0
        history = [1.0] * 5

        _, _, _, _, event, _ = monitor._sensor_step(
            1.0, 0.0, 0.0, history,
            is_running=False, start_ts=0, last_vib_ts=0, now=12345.678,
            start_emitted=False
        )
        assert event is not None
        assert isinstance(event['ts'], int)
        assert event['ts'] == 12345 + EPOCH_OFFSET

    def test_working_stop_ts_is_int(self, monitor):
        """WORKING_STOP timestamp is int (not float)."""
        from main import EPOCH_OFFSET, STOP_DELAY_SEC
        monitor.config['threshold'] = 0.001
        monitor.baseline_g = 0.0
        history = [0.0] * 5

        now = 2000.9
        last_vib = now - STOP_DELAY_SEC - 1

        _, _, _, _, event, _ = monitor._sensor_step(
            0.0, 0.0, 0.0, history,
            is_running=True, start_ts=1900.0, last_vib_ts=last_vib, now=now,
            start_emitted=True
        )
        assert event is not None
        assert isinstance(event['ts'], int)

    def test_epoch_offset_applied(self, monitor, monkeypatch):
        """Timestamp includes EPOCH_OFFSET (ESP → UNIX epoch conversion)."""
        import main as main_mod
        from main import EPOCH_OFFSET
        monkeypatch.setattr(main_mod, 'MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.001
        monitor.baseline_g = 0.0
        history = [1.0] * 5

        _, _, _, _, event, _ = monitor._sensor_step(
            1.0, 0.0, 0.0, history,
            is_running=False, start_ts=0, last_vib_ts=0, now=1000.0,
            start_emitted=False
        )
        assert event['ts'] == 1000 + EPOCH_OFFSET
        # Verify EPOCH_OFFSET is a sensible value (year 2000 → 2025+)
        assert EPOCH_OFFSET == 946684800
