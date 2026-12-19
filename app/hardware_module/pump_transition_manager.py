import time
import math

class PumpTransitionManager:
    """
    Hardware transition and stabilization buffer (Hardware Abstraction Layer).
    Handles pump cold starts, physical delays, and fluctuations within the allowed tolerance.
    The decoupled main state machine only needs to call update() and check is_ready().
    """
    def __init__(
        self,
        tolerance_mbar=2.5,
        steady_duration_sec=5.0,
        timeout_sec=180.0,
        clock=None,
        required_consecutive_samples=None,
    ):
        """
        :param tolerance_mbar: Allowed physical fluctuation tolerance; a value slightly above the
        maximum standard deviation in test data is suggested, such as 2.5 mbar.
        :param steady_duration_sec: Required continuous time within tolerance before pressure is
        considered stable.
        :param timeout_sec: Hardware timeout deadline; allow sufficient time for very long cold
        starts, such as those exceeding 120 seconds.
        """
        self.tolerance = tolerance_mbar
        self.steady_duration = steady_duration_sec
        self.timeout = timeout_sec
        self._clock = clock or time.monotonic
        self.required_consecutive_samples = (
            None
            if required_consecutive_samples is None
            else max(1, int(required_consecutive_samples))
        )
        self.uses_sample_token = self.required_consecutive_samples is not None
        
        # Target state
        self.target_oil = 0.0
        self.target_water = 0.0
        self.channel_targets = None
        self.channel_in_range_since: dict[str, float | None] = {}
        
        # Timer state
        self.transition_start_time = 0.0
        self.oil_in_range_since = None    # Start time of the oil channel's continuous in-tolerance interval
        self.water_in_range_since = None  # Start time of the water channel's continuous in-tolerance interval
        self.consecutive_in_range_samples = 0
        self._last_sample_token = None
        
        # Result state
        self._is_ready = False
        self.is_timeout = False

    @property
    def tolerance_mbar(self):
        """Compatibility/read-only name used by runtime basis checks."""
        return float(self.tolerance)

    def set_target(self, p_oil, p_water, *, sample_token=None):
        """
        Called when the main loop issues new pressure targets.
        Reset all timers and steady-state decisions.
        """
        self.channel_targets = None
        self.target_oil = float(p_oil)
        self.target_water = float(p_water)
        
        self.transition_start_time = self._clock()
        self.oil_in_range_since = None
        self.water_in_range_since = None
        self.consecutive_in_range_samples = 0
        # A pressure value sampled before the command must not count toward the
        # new target. The next newly published token is the first eligible one.
        self._last_sample_token = sample_token
        
        self._is_ready = False
        self.is_timeout = False
        print(f"[Hardware Buffer] 🎯 New targets (O:{self.target_oil}, W:{self.target_water}); monitoring pressure transition...")

    def update(self, real_oil, real_water, *, sample_token=None):
        """
        Called once per frame by the main loop with measured hardware pressures.
        Return the Boolean is_ready value to indicate whether the hardware has stabilized.
        """
        if self._is_ready or self.is_timeout:
            return self._is_ready

        current_time = self._clock()
        
        # 1. Check the timeout to prevent an endless wait if the pump leaks or fails completely.
        if current_time - self.transition_start_time > self.timeout:
            print(f"[Hardware Buffer] ⚠️ Warning: pressure-ready timeout ({self.timeout}s).")
            self.is_timeout = True
            return False

        if self.uses_sample_token:
            if sample_token is None or sample_token == self._last_sample_token:
                return False
            self._last_sample_token = sample_token

            both_in_range = bool(
                abs(real_oil - self.target_oil) <= self.tolerance
                and abs(real_water - self.target_water) <= self.tolerance
            )
            self.consecutive_in_range_samples = (
                self.consecutive_in_range_samples + 1 if both_in_range else 0
            )
            required_samples = self.required_consecutive_samples
            if required_samples is None:
                raise RuntimeError("sample-token mode requires a consecutive-sample threshold")
            if self.consecutive_in_range_samples >= required_samples:
                total_time = current_time - self.transition_start_time
                print(
                    "[Hardware Buffer] ✅ Pressure ready. "
                    f"(elapsed: {total_time:.1f}s, tolerance: ±{self.tolerance}mbar, "
                    f"consecutive fresh samples: {self.consecutive_in_range_samples})"
                )
                self._is_ready = True
            return self._is_ready

        # 2. Check whether the oil pressure is within tolerance.
        if abs(real_oil - self.target_oil) <= self.tolerance:
            if self.oil_in_range_since is None:
                self.oil_in_range_since = current_time # Start timing on entry into the tolerance band.
        else:
            self.oil_in_range_since = None # Reset the timer immediately whenever pressure leaves the tolerance band.

        # 3. Check whether the water pressure is within tolerance.
        if abs(real_water - self.target_water) <= self.tolerance:
            if self.water_in_range_since is None:
                self.water_in_range_since = current_time
        else:
            self.water_in_range_since = None

        # 4. Check that both channels satisfy the continuous stabilization-duration requirement.
        oil_steady = (self.oil_in_range_since is not None) and (current_time - self.oil_in_range_since >= self.steady_duration)
        water_steady = (self.water_in_range_since is not None) and (current_time - self.water_in_range_since >= self.steady_duration)

        if oil_steady and water_steady:
            # Record the total elapsed time for subsequent analysis and feature extraction.
            total_time = current_time - self.transition_start_time
            print(f"[Hardware Buffer] ✅ Pressure ready. (elapsed: {total_time:.1f}s, tolerance: ±{self.tolerance}mbar)")
            self._is_ready = True

        return self._is_ready
        
    def is_ready(self):
        return self._is_ready

    def set_channel_targets(self, targets, *, sample_token=None):
        if not targets or not all(math.isfinite(float(v)) for v in targets.values()):
            raise ValueError('Complete finite channel targets are required')
        self.set_target(0.0, 0.0, sample_token=sample_token)
        self.channel_targets = {str(k): float(v) for k, v in targets.items()}
        self.channel_in_range_since = {k: None for k in targets}

    def update_channels(self, actual, *, sample_token=None):
        if self.channel_targets is None:
            raise RuntimeError('Channel targets have not been armed')
        if self._is_ready or self.is_timeout:
            return self._is_ready
        now = self._clock()
        if now - self.transition_start_time > self.timeout:
            self.is_timeout = True
            return False
        if self.uses_sample_token:
            if sample_token is None or sample_token == self._last_sample_token:
                return False
            self._last_sample_token = sample_token
        good = {}
        for channel, target in self.channel_targets.items():
            value = actual.get(channel)
            good[channel] = value is not None and math.isfinite(float(value)) and abs(float(value) - target) <= self.tolerance
            if not good[channel]:
                self.channel_in_range_since[channel] = None
            elif self.channel_in_range_since[channel] is None:
                self.channel_in_range_since[channel] = now
        if self.uses_sample_token:
            self.consecutive_in_range_samples = self.consecutive_in_range_samples + 1 if all(good.values()) else 0
            self._is_ready = self.consecutive_in_range_samples >= int(self.required_consecutive_samples or 1)
        else:
            self._is_ready = all(since is not None and now - since >= self.steady_duration for since in self.channel_in_range_since.values())
        return self._is_ready
