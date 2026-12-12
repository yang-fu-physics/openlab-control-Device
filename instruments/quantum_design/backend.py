"""Quantum Design MultiVu, one QDInstrument session per physical platform."""

from __future__ import annotations

import math
import time
from pathlib import Path

from labcontrol.config import InstrumentConfig
from labcontrol.instruments.base import InstrumentError, SafetyViolation, SystemInstrument


class QuantumDesign(SystemInstrument):
    def __init__(self, config: InstrumentConfig) -> None:
        super().__init__(config)
        self._panels = {p.control_id: p for p in config.panels if p.enabled}
        self._ppms = config.extras["platform"] == "PPMS"
        self._device = None
        self._commands: dict[str, tuple[float, float]] = {}
        self._speeds: dict[float, int] = {}

    def _validate_configuration(self) -> None:
        opts = self.config.extras
        if not self._panels:
            raise InstrumentError("Enable at least one QD panel", "QD_CONFIG")
        roles = {"temperature": "sample_temp", "field": "field", "angle": "none"}
        for key, panel in self._panels.items():
            if panel.role not in ("none", roles[key]):
                raise InstrumentError(f"Invalid role for {key}: {panel.role}", "QD_CONFIG")
        source = opts["temperature_source"]
        if not self._ppms:
            if "angle" in self._panels or source != "MultiVu" or opts["field_mode"] != "Driven":
                raise InstrumentError(
                    "MPMS 3 requires angle disabled, MultiVu temperature and Driven field",
                    "QD_CONFIG",
                )
            return
        if source == "PPMS probe item" and opts["probe_item"] < 4:
            raise InstrumentError("Configure the calibrated PPMS probe temperature item", "QD_CONFIG")
        if "angle" not in self._panels:
            return
        if "temperature" in self._panels and source == "MultiVu":
            raise InstrumentError(
                "Rotator requires a probe item or verified $ALT_TEMP in the probe CFG",
                "QD_CONFIG",
            )
        # Model 6000 MOVE takes a discrete slowdown code, not a speed in degrees.
        try:
            for pair in opts["motor_rates"].split(","):
                speed, code = pair.split(":")
                rate, slowdown = float(speed), int(code)
                if (
                    not 0 < rate < math.inf or not 0 <= slowdown <= 14
                    or rate in self._speeds or slowdown in self._speeds.values()
                ):
                    raise ValueError(pair)
                self._speeds[rate] = slowdown
        except ValueError as exc:
            raise InstrumentError("Invalid PPMS motor table (deg/min:slowdown)", "QD_CONFIG") from exc
        if self._panels["angle"].default_rate_per_minute not in self._speeds:
            raise InstrumentError("Default angle rate must be in the motor table", "QD_CONFIG")

    def open(self) -> None:
        self.close()
        self._validate_configuration()
        opts = self.config.extras
        path = Path(opts["dll_path"])
        if not path.is_absolute() or not path.is_file():
            raise InstrumentError("Set the absolute path to QDInstrument.dll", "QD_CONFIG")
        try:
            import clr
        except ImportError as exc:
            raise InstrumentError("QDInstrument requires pythonnet 3 on Windows", "QD_CONFIG") from exc
        clr.AddReference(str(path))
        from QuantumDesign.QDInstrument import QDInstrumentBase, QDInstrumentFactory
        from System import Exception as ClrException

        self._api = QDInstrumentBase
        self._clr_error = ClrException
        platform = self._api.QDInstrumentType
        self._device = self._call(
            QDInstrumentFactory.GetQDInstrument,
            platform.PPMS if self._ppms else platform.SVSM,
            opts["remote"], opts["host"], opts["port"],
        )
        self.read_status()

    def close(self) -> None:
        # QDInstrumentBase has no Close/Dispose. Release the worker's reference.
        self._device = None
        self._commands.clear()
        self._speeds.clear()

    def _call(self, method, *args, write=False):
        try:
            return method(*args)
        except self._clr_error as exc:
            # The DLL wraps remote failures in a private QDInstrumentCommException.
            # A server fault or bad conversion is not evidence of a lost connection.
            cause = exc.GetBaseException()
            if cause.GetType().FullName not in {
                "System.Net.Sockets.SocketException",
                "System.ServiceModel.EndpointNotFoundException",
                "System.ServiceModel.CommunicationObjectFaultedException",
                "System.ServiceModel.CommunicationObjectAbortedException",
                "System.TimeoutException",
            } and cause.HResult & 0xFFFFFFFF not in (
                0x80010108, 0x800706BA, 0x800706BE,  # RPC disconnected, unavailable, failed
            ):
                raise
            code = "INSTRUMENT_WRITE_RESULT_UNKNOWN" if write else "LINK_LOST"
            raise InstrumentError(str(cause.Message), code, self.config.id) from exc

    @staticmethod
    def _check(code: int, operation: str) -> None:
        if code not in (0, 1):
            raise InstrumentError(f"{operation} returned {code}", "QD_COMMAND_FAILED")

    def _ppms_command(self, command: str, *, write: bool = False) -> str:
        code, reply, error = self._call(
            self._device.SendPPMSCommand, command, "", "", 0, 0.0, write=write
        )
        self._check(code, command)
        if error or (write and reply and reply.strip()):
            raise InstrumentError(f"{command}: {error or reply}", "QD_COMMAND_FAILED")
        if not write and not reply:
            raise InstrumentError(f"Empty {command} response", "QD_READBACK")
        return reply

    def _read(self, control: str) -> tuple[float, bool, float | None]:
        if self._device is None:
            raise InstrumentError("QDInstrument is closed", "NOT_CONNECTED")
        angle_target = None
        if control == "temperature":
            code, value, status = self._call(
                self._device.GetTemperature, math.nan, self._api.TemperatureStatus.TemperatureUnknown
            )
            self._check(code, "GetTemperature")
            if self.config.extras["temperature_source"] == "PPMS probe item":
                code, value = self._call(
                    self._device.GetPPMSItem, self.config.extras["probe_item"], math.nan, False
                )
                self._check(code, "GetPPMSItem")
            if int(status) not in (1, 2, 5, 6, 7) or value <= 0:
                raise InstrumentError(f"Temperature {value} K, status {status}", "QD_TEMPERATURE")
            ready = int(status) == 1
        elif control == "field":
            code, value, status = self._call(
                self._device.GetField, math.nan, self._api.FieldStatus.MagnetUnknown
            )
            self._check(code, "GetField")
            if int(status) not in range(1, 8):
                raise InstrumentError(f"Magnetic field status {status}", "QD_FIELD")
            ready = int(status) in (1, 4)
        else:
            try:
                _, scale, _, _ = self._ppms_command("MOVECFG?").split(",")
                count, target, _, _ = self._ppms_command("$MOVE?").split(",")
                step = float(scale)
                if not 0 < step < math.inf:
                    raise ValueError(scale)
                value = int(count) * step
                angle_target = int(target) * step
                ready = int(count) == int(target)
            except ValueError as exc:
                raise InstrumentError(f"Invalid rotator response: {exc}", "QD_READBACK") from exc
        if not math.isfinite(value):
            raise InstrumentError(f"Invalid {control}: {value}", "QD_READBACK")
        return value, ready, angle_target

    def _setpoint(self, control: str) -> tuple[float, float]:
        try:
            if control == "temperature":
                target, rate, _ = self._ppms_command("TEMP?").split(",")
                rate_per_minute = float(rate)
            else:
                target, rate, _, _ = self._ppms_command("FIELD?").split(",")
                rate_per_minute = float(rate) * 60
            value = float(target)
        except ValueError as exc:
            raise InstrumentError(f"Invalid {control} setpoint: {exc}", "QD_READBACK") from exc
        if not math.isfinite(value) or not 0 < rate_per_minute < math.inf:
            raise InstrumentError(f"Invalid {control} setpoint or rate", "QD_READBACK")
        return value, rate_per_minute

    def read_status(self) -> dict:
        readings = {}
        controls = {}
        for key in self._panels:
            readings[key], ready, angle_target = self._read(key)
            if key == "angle":
                target = angle_target
                commanded, rate = self._commands.get(key, (None, None))
                if commanded != target:
                    rate = None
            elif self._ppms:
                target, rate = self._setpoint(key)
            else:
                target, rate = self._commands.get(key, (None, None))
            controls[key] = dict(target=target, rate=rate, ready=ready, moving=not ready)
        return {
            "value": readings.pop(self.config.main_reading),
            "auxiliary": readings,
            "controls": controls,
        }

    def read_measurement(self) -> dict:
        readings = {key: self._read(key)[0] for key in self._panels}
        return {"value": readings.pop(self.config.main_reading), "auxiliary": readings}

    def set_target(
        self, value: float, rate_per_minute: float, mode: str = "Settle", *, control: str
    ) -> None:
        panel = self._panels.get(control)
        if panel is None:
            raise InstrumentError(f"Disabled QD control: {control}", "TARGET_NOT_CONTROLLABLE")
        if not panel.min_value <= value <= panel.max_value:
            raise SafetyViolation(f"{control} target {value} out of range", "TARGET_OUT_OF_RANGE")
        if not 0 < rate_per_minute <= panel.max_rate_per_minute:
            raise SafetyViolation(f"Invalid {control} rate {rate_per_minute}", "RATE_OUT_OF_RANGE")
        self._read(control)
        self._write(control, value, rate_per_minute)

    def _write(self, control: str, value: float, rate_per_minute: float, *, hold=False) -> None:
        opts = self.config.extras
        if control == "temperature":
            code = self._call(
                self._device.SetTemperature, value, rate_per_minute,
                getattr(self._api.TemperatureApproach, opts["temperature_approach"]), write=True,
            )
            self._check(code, "SetTemperature")
        elif control == "field":
            code = self._call(
                self._device.SetField, value, rate_per_minute / 60,
                self._api.FieldApproach.NoOvershoot if hold else
                getattr(self._api.FieldApproach, opts["field_approach"]),
                getattr(self._api.FieldMode, opts["field_mode"]), write=True,
            )
            self._check(code, "SetField")
        else:
            if rate_per_minute not in self._speeds:
                raise SafetyViolation("Rate not in PPMS motor table", "RATE_OUT_OF_RANGE")
            self._ppms_command(f"MOVE {value:.12g} 0 {self._speeds[rate_per_minute]}", write=True)
        if not self._ppms:
            self._commands[control] = (value, rate_per_minute)
            return
        # MultiVu may acknowledge before the controller applies the target.
        # Poll for adoption only. Never issue the write twice.
        deadline = time.monotonic() + 2.0
        try:
            while True:
                if control == "angle":
                    _, _, actual = self._read(control)
                    if abs(actual - value) <= self._panels[control].stability.tolerance:
                        self._commands[control] = (actual, rate_per_minute)
                        return
                else:
                    actual, rate = self._setpoint(control)
                    if math.isclose(actual, value, abs_tol=1e-3) and math.isclose(
                        rate, rate_per_minute, abs_tol=1e-3
                    ):
                        return
                if time.monotonic() >= deadline:
                    raise InstrumentError(
                        f"{control} reports target {actual}, setpoint or rate differs from request",
                        "QD_SETPOINT_MISMATCH",
                    )
                time.sleep(0.2)
        except InstrumentError as exc:
            if exc.code != "LINK_LOST":
                raise
            raise InstrumentError(str(exc), "INSTRUMENT_WRITE_RESULT_UNKNOWN") from exc

    def hold(self, *, control: str) -> None:
        if control not in self._panels:
            raise InstrumentError(f"Disabled QD control: {control}", "TARGET_NOT_CONTROLLABLE")
        current, _, _ = self._read(control)
        panel = self._panels[control]
        if not panel.min_value <= current <= panel.max_value:
            raise SafetyViolation(f"Cannot hold {control} at {current}", "TARGET_OUT_OF_RANGE")
        self._write(control, current, panel.default_rate_per_minute, hold=True)
