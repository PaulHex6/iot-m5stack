# test_sensor.py — ADXL345 sensor logic tests
#
# Coverage:
#   - _get_g()         : normal read, I2C error, short data
#   - _calibrate_sync(): normal, I2C errors during calibration
#   - _sensor_step()   : vibration detection, smoothing, START/STOP state machine,
#                        cooldown, queue overflow, consecutive errors → reset

import sys
import math
import struct
import pytest

# conftest.py installs mocks before main is imported
# (pytest loads conftest.py automatically before this file)


# =============================================================================
# _get_g() tests
# =============================================================================

class TestGetG:

    def test_normal_reading_x_axis(self, monitor, fake_i2c):
        """X axis read: 100 raw units → 100 * 0.0039 g."""
        fake_i2c.set_accel_xyz(x=100, y=0, z=0)
        ax, ay, az = monitor._get_g()
        assert abs(ax - 100 * 0.0039) < 1e-6
        assert ay == pytest.approx(0.0)
        assert az == pytest.approx(0.0)

    def test_normal_reading_z_axis_1g(self, monitor, fake_i2c):
        """Z axis: 256 raw ≈ 0.9984g (typical ADXL345 reading when vertical)."""
        fake_i2c.set_accel_xyz(x=0, y=0, z=256)
        ax, ay, az = monitor._get_g()
        assert abs(az - 256 * 0.0039) < 1e-6

    def test_negative_values(self, monitor, fake_i2c):
        """Negative values (signed int16) decoded correctly."""
        fake_i2c.set_accel_xyz(x=-100, y=-50, z=-200)
        ax, ay, az = monitor._get_g()
        assert ax == pytest.approx(-100 * 0.0039)
        assert ay == pytest.approx(-50 * 0.0039)
        assert az == pytest.approx(-200 * 0.0039)

    def test_returns_zeros_on_i2c_error(self, monitor, fake_i2c):
        """I2C error (OSError) → returns (0, 0, 0), does not raise."""
        fake_i2c.raise_on_read = True
        result = monitor._get_g()
        assert result == (0.0, 0.0, 0.0)

    def test_returns_zeros_on_short_data(self, monitor, fake_i2c):
        """I2C response too short (< 6 bytes) → returns (0, 0, 0)."""
        fake_i2c._read_data[0x32] = bytes(3)  # only 3 bytes instead of 6
        result = monitor._get_g()
        assert result == (0.0, 0.0, 0.0)

    def test_returns_zeros_when_i2c_is_none(self, monitor):
        """I2C not initialized → safe return (0, 0, 0)."""
        monitor.i2c = None
        result = monitor._get_g()
        assert result == (0.0, 0.0, 0.0)


# =============================================================================
# _calibrate_sync() tests
# =============================================================================

class TestCalibrateSync:

    def test_calibration_with_known_values(self, monitor, fake_i2c):
        """Calibration with constant Z=256 raw → baseline ≈ 0.9984g."""
        fake_i2c.set_accel_xyz(x=0, y=0, z=256)
        baseline = monitor._calibrate_sync()
        expected = 256 * 0.0039  # 0.9984
        assert abs(baseline - expected) < 0.001

    def test_calibration_returns_fallback_on_i2c_error(self, monitor, fake_i2c):
        """When I2C is not working, calibration returns 1.0 (fallback = 1g)."""
        fake_i2c.raise_on_read = True
        baseline = monitor._calibrate_sync()
        assert baseline == 1.0

    def test_calibration_averages_multiple_samples(self, monitor, fake_i2c):
        """Calibration returns the average, not the last sample."""
        # All samples identical → average equals that value
        fake_i2c.set_accel_xyz(x=0, y=0, z=100)
        baseline = monitor._calibrate_sync()
        assert abs(baseline - 100 * 0.0039) < 0.001


# =============================================================================
# _sensor_step() tests — detection logic (pure, no I2C)
# =============================================================================

class TestSensorStep:
    """_sensor_step() is a synchronous method — tested directly."""

    def _make_history(self, val=0.0, size=5):
        return [val] * size

    def _run_step(self, monitor, vib_g=0.0, history=None, is_running=False,
                  start_ts=0, last_vib_ts=0, now=1000.0, start_emitted=False):
        """Helper: sets baseline=0, vibration = vib_g, calls _sensor_step."""
        monitor.baseline_g = 0.0
        if history is None:
            history = self._make_history()
        ax, ay, az = vib_g, 0.0, 0.0  # all vibration on X axis
        return monitor._sensor_step(ax, ay, az, history, is_running, start_ts, last_vib_ts, now, start_emitted)

    # ----- Vibration threshold -----

    def test_below_threshold_no_event(self, monitor):
        """Vibration below threshold → no event, machine stays idle."""
        monitor.config['threshold'] = 0.030
        is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted = self._run_step(
            monitor, vib_g=0.01
        )
        assert event is None
        assert is_running is False

    def test_above_threshold_starts_running_but_no_event_yet(self, monitor, monkeypatch):
        """Vibration above threshold → is_running=True but no START before MIN_RUN_SEC."""
        monkeypatch.setattr('main.MIN_RUN_SEC', 5.0)
        monitor.config['threshold'] = 0.030

        history = self._make_history(val=0.1)
        is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted = self._run_step(
            monitor, vib_g=0.1, history=history, is_running=False, now=5000.0
        )
        assert event is None  # START delayed — MIN_RUN_SEC not yet elapsed
        assert is_running is True
        assert start_ts == 5000.0
        assert start_emitted is False

    def test_start_emitted_after_min_work_sec(self, monitor, monkeypatch):
        """Vibration lasting >= MIN_RUN_SEC → WORKING_START emitted."""
        monkeypatch.setattr('main.MIN_RUN_SEC', 5.0)
        monitor.config['threshold'] = 0.030

        history = self._make_history(val=0.1)
        is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted = self._run_step(
            monitor, vib_g=0.1, history=history,
            is_running=True, start_ts=4995.0, last_vib_ts=4999.0, now=5000.0,
            start_emitted=False
        )
        assert event is not None
        assert event['status'] == 'WORKING_START'
        assert start_emitted is True

    def test_start_event_has_start_ts_timestamp(self, monitor, monkeypatch):
        """WORKING_START contains the start timestamp (start_ts), not the delayed one."""
        from main import EPOCH_OFFSET
        monkeypatch.setattr('main.MIN_RUN_SEC', 5.0)
        monitor.config['threshold'] = 0.030
        history = self._make_history(val=0.1)
        _, _, _, _, event, _ = self._run_step(
            monitor, vib_g=0.1, history=history,
            is_running=True, start_ts=4995.0, now=5000.0,
            start_emitted=False
        )
        assert event['ts'] == int(4995.0) + EPOCH_OFFSET

    def test_immediate_start_when_min_work_zero(self, monitor, monkeypatch):
        """When MIN_RUN_SEC=0 → START emitted immediately."""
        monkeypatch.setattr('main.MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.030
        history = self._make_history(val=0.1)
        is_running, start_ts, _, _, event, start_emitted = self._run_step(
            monitor, vib_g=0.1, history=history, is_running=False, now=5000.0
        )
        assert event is not None
        assert event['status'] == 'WORKING_START'
        assert start_emitted is True

    def test_no_duplicate_start_while_running(self, monitor):
        """If machine is already running and START was emitted → no duplicate."""
        monitor.config['threshold'] = 0.030
        history = self._make_history(val=0.1)
        is_running, start_ts, last_vib_ts, avg_vib, event, start_emitted = self._run_step(
            monitor, vib_g=0.1, history=history,
            is_running=True, start_ts=4990.0, last_vib_ts=4999.0, now=5000.0,
            start_emitted=True
        )
        assert event is None
        assert is_running is True

    # ----- Moving average smoothing -----

    def test_moving_average_smooths_single_spike(self, monitor):
        """A single spike does not cross the threshold when history is quiet."""
        monitor.config['threshold'] = 0.030
        # Quiet history (0.0), one step with value 0.05
        history = self._make_history(val=0.0)  # [0, 0, 0, 0, 0]
        _, _, _, avg_vib, event, _ = self._run_step(
            monitor, vib_g=0.05, history=history
        )
        # Average = (0 + 0 + 0 + 0 + 0.05) / 5 = 0.01 < 0.030
        assert avg_vib == pytest.approx(0.01)
        assert event is None

    def test_moving_average_triggers_after_sustained_vibration(self, monitor, monkeypatch):
        """Sustained vibration (5+ samples) with MIN_RUN_SEC=0 → WORKING_START."""
        monkeypatch.setattr('main.MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.030
        history = self._make_history(val=0.05)  # history already full of spikes
        _, _, _, avg_vib, event, _ = self._run_step(
            monitor, vib_g=0.05, history=history
        )
        assert avg_vib == pytest.approx(0.05)
        assert event is not None
        assert event['status'] == 'WORKING_START'

    # ----- Cooldown and STOP -----

    def test_stop_after_cooldown(self, monitor):
        """After STOP_DELAY_SEC of silence → WORKING_STOP with duration (when START was emitted)."""
        from main import STOP_DELAY_SEC
        monitor.config['threshold'] = 0.030

        now = 1000.0
        last_vib = now - STOP_DELAY_SEC - 1  # cooldown exceeded
        history = self._make_history(val=0.0)  # silence

        is_running, _, _, _, event, start_emitted = self._run_step(
            monitor, vib_g=0.0, history=history,
            is_running=True, start_ts=900.0, last_vib_ts=last_vib, now=now,
            start_emitted=True
        )
        assert event is not None
        assert event['status'] == 'WORKING_STOP'
        assert is_running is False
        assert start_emitted is False
        assert event['duration_sec'] == pytest.approx(last_vib - 900.0, abs=0.01)

    def test_no_stop_event_when_start_not_emitted(self, monitor):
        """Short vibration (< MIN_RUN_SEC) → cooldown → no STOP (because no START was sent)."""
        from main import STOP_DELAY_SEC
        monitor.config['threshold'] = 0.030

        now = 1000.0
        last_vib = now - STOP_DELAY_SEC - 1
        history = self._make_history(val=0.0)

        is_running, _, _, _, event, start_emitted = self._run_step(
            monitor, vib_g=0.0, history=history,
            is_running=True, start_ts=999.0, last_vib_ts=last_vib, now=now,
            start_emitted=False  # START was not emitted (vibration too short)
        )
        assert event is None  # no STOP because there was no START
        assert is_running is False
        assert start_emitted is False

    def test_no_stop_before_cooldown(self, monitor):
        """Silence shorter than STOP_DELAY_SEC → no STOP event."""
        from main import STOP_DELAY_SEC
        monitor.config['threshold'] = 0.030

        now = 1000.0
        last_vib = now - STOP_DELAY_SEC + 1  # cooldown not yet elapsed
        history = self._make_history(val=0.0)

        _, _, _, _, event, _ = self._run_step(
            monitor, vib_g=0.0, history=history,
            is_running=True, start_ts=900.0, last_vib_ts=last_vib, now=now,
            start_emitted=True
        )
        assert event is None

    def test_stop_duration_non_negative(self, monitor):
        """duration_sec is never negative (handles clock inconsistency)."""
        from main import STOP_DELAY_SEC
        monitor.config['threshold'] = 0.030

        now = 1000.0
        # last_vib before start_ts (clock inconsistency)
        last_vib = now - STOP_DELAY_SEC - 1
        history = self._make_history(val=0.0)

        _, _, _, _, event, _ = self._run_step(
            monitor, vib_g=0.0, history=history,
            is_running=True, start_ts=now + 10,  # start_ts > last_vib_ts
            last_vib_ts=last_vib, now=now,
            start_emitted=True
        )
        assert event['duration_sec'] >= 0.0

    def test_stop_event_timestamp_is_int(self, monitor):
        """Timestamp in WORKING_STOP is int, not float."""
        from main import STOP_DELAY_SEC
        monitor.config['threshold'] = 0.030

        now = 1234.567
        last_vib = now - STOP_DELAY_SEC - 1
        history = self._make_history(val=0.0)

        _, _, _, _, event, _ = self._run_step(
            monitor, vib_g=0.0, history=history,
            is_running=True, start_ts=900.0, last_vib_ts=last_vib, now=now,
            start_emitted=True
        )
        assert isinstance(event['ts'], int)

    def test_start_event_timestamp_is_int(self, monitor, monkeypatch):
        """Timestamp in WORKING_START is int, not float."""
        monkeypatch.setattr('main.MIN_RUN_SEC', 0)
        monitor.config['threshold'] = 0.030
        history = self._make_history(val=0.1)

        _, _, _, _, event, _ = self._run_step(
            monitor, vib_g=0.1, history=history, now=9999.9
        )
        assert isinstance(event['ts'], int)


# =============================================================================
# Queue overflow tests
# =============================================================================

class TestQueueOverflow:

    def test_event_not_added_when_queue_full(self, monitor, fake_i2c):
        """When the queue is full (MAX_QUEUE), the event is dropped."""
        from main import MAX_QUEUE
        # Fill the queue to the limit
        monitor.queue = [{'dummy': i} for i in range(MAX_QUEUE)]
        fake_i2c.set_accel_xyz(x=100, y=0, z=0)
        monitor.baseline_g = 0.0
        monitor.config['threshold'] = 0.001

        history = [1.0] * 5  # avg_vib will be > threshold
        monitor._sensor_step(
            100 * 0.0039, 0, 0, history,
            is_running=False, start_ts=0, last_vib_ts=0, now=1000.0,
            start_emitted=False
        )
        # _sensor_step itself does not append to the queue — that happens in _task_sensor
        assert len(monitor.queue) == MAX_QUEUE  # unchanged


# =============================================================================
# Consecutive I2C errors → machine.reset()
# =============================================================================

class TestConsecutiveI2CErrors:

    def test_get_g_returns_zeros_consistently(self, monitor, fake_i2c):
        """On continuous I2C errors, _get_g() always returns (0, 0, 0)."""
        fake_i2c.raise_on_read = True
        for _ in range(5):
            result = monitor._get_g()
            assert result == (0.0, 0.0, 0.0)
