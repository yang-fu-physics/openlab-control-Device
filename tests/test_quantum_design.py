from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
CORE_SRC = ROOT.parent / "OpenLabControl" / "src"
if CORE_SRC.is_dir():
    sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(ROOT))

from instruments.quantum_design.backend import QuantumDesign
from labcontrol.instrument_configuration import _configured_instance
from labcontrol.instrument_manager import InstrumentManager
from labcontrol.instruments.base import InstrumentError, SafetyViolation
from labcontrol.instruments.manifest import load_instrument_manifest
from labcontrol.instruments.worker import _reading_payload


DRIVER = ROOT / "instruments" / "quantum_design"
MANIFEST = load_instrument_manifest(DRIVER)
API = SimpleNamespace(
    QDInstrumentType=SimpleNamespace(PPMS=0, SVSM=3),
    TemperatureStatus=SimpleNamespace(TemperatureUnknown=0),
    FieldStatus=SimpleNamespace(MagnetUnknown=0),
    TemperatureApproach=SimpleNamespace(NoOvershoot=1, FastSettle=0),
    FieldApproach=SimpleNamespace(Linear=0, NoOvershoot=1, Oscillate=2),
    FieldMode=SimpleNamespace(Driven=1, Persistent=0),
)


class ClrFailure(Exception):
    def __init__(self, name):
        self.name = name
        self.Message = name
        self.HResult = 0

    def GetBaseException(self):
        return self

    def GetType(self):
        return SimpleNamespace(FullName=self.name)


class QuantumDesignTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock(spec=[
            "GetTemperature", "GetField", "GetPPMSItem", "SendPPMSCommand",
            "SetTemperature", "SetField",
        ])
        self.device.GetTemperature.return_value = (0, 31.25, 1)
        self.device.GetField.return_value = (0, -500.0, 4)
        self.device.GetPPMSItem.return_value = (0, 30.5)
        self.device.SetTemperature.return_value = 0
        self.device.SetField.return_value = 0
        self.responses = {
            "MOVECFG?": "1,0.01,360,1", "$MOVE?": "1200,1200,0,0",
        }
        self.device.SendPPMSCommand.side_effect = self.command
        self.factory = Mock(return_value=self.device)
        modules = patch.dict(sys.modules, {
            "clr": SimpleNamespace(AddReference=Mock()),
            "QuantumDesign.QDInstrument": SimpleNamespace(
                QDInstrumentBase=API, QDInstrumentFactory=SimpleNamespace(GetQDInstrument=self.factory)
            ),
            "System": SimpleNamespace(Exception=ClrFailure),
        })
        modules.start()
        self.addCleanup(modules.stop)

    def command(self, command, *args):
        return 0, self.responses[command], ""

    def driver(self, keys=("temperature", "field"), **options):
        roles = {"temperature": "sample_temp", "field": "field", "angle": "none"}
        panels = []
        for key, role in roles.items():
            panel = dict(id=key, enabled=key in keys)
            if panel["enabled"]:
                panel.update(order=keys.index(key) + 1, role=role, reading=key)
            panels.append(panel)
        raw = dict(id="qd", panels=panels, dll_path=str(DRIVER / "backend.py"), **options)
        config = _configured_instance(raw, MANIFEST, ROOT, DRIVER, builtin=False)
        return QuantumDesign(config)

    def rotator(self):
        return self.driver(
            ("temperature", "field", "angle"),
            temperature_source="PPMS probe item", probe_item=21, motor_rates="60:3,30:5",
        )

    def test_open_is_read_only_and_all_three_panels_share_one_session(self):
        qd = self.rotator()
        self.factory.assert_not_called()
        qd.open()
        self.factory.assert_called_once_with(0, True, "127.0.0.1", 11000)
        self.device.SetTemperature.assert_not_called()
        self.device.SetField.assert_not_called()
        self.assertEqual([c.args[0] for c in self.device.SendPPMSCommand.call_args_list],
                         ["MOVECFG?", "$MOVE?"])
        result = _reading_payload(qd.read_status())
        self.assertEqual(result["value"], 30.5)
        self.assertEqual(result["auxiliary"], {"angle": 12.0, "field": -500})
        self.assertTrue(all(state["ready"] for state in result["controls"].values()))
        for key in ("temperature", "field"):
            self.assertTrue(result["controls"][key]["use_commanded_target"])
            self.assertNotIn("target", result["controls"][key])
            self.assertNotIn("rate", result["controls"][key])
        self.assertEqual(result["controls"]["angle"]["target"], 12)
        qd.close()
        qd.close()
        with self.assertRaisesRegex(InstrumentError, "closed"):
            qd.read_status()

    def test_probe_used_for_measurement_and_hold_never_block_temperature(self):
        qd = self.rotator()
        qd.open()
        self.device.GetPPMSItem.return_value = (0, 25.75)
        self.assertEqual(qd.read_measurement()["value"], 25.75)
        self.assertEqual(qd.hold(control="temperature"), {"target": 25.75, "rate": 1})
        self.device.SetTemperature.assert_called_once_with(25.75, 1, 1)
        self.assertEqual(self.device.GetPPMSItem.call_args.args[0], 21)

    def test_invalid_probe_blocks_measurement_set_and_hold_without_reconnect(self):
        qd = self.rotator()
        qd.open()
        for invalid in (math.nan, math.inf, 0, -1):
            self.device.GetPPMSItem.return_value = (0, invalid)
            for operation in (qd.read_status, qd.read_measurement,
                              lambda: qd.hold(control="temperature"),
                              lambda: qd.set_target(4, 1, control="temperature")):
                with self.assertRaises(InstrumentError) as raised:
                    operation()
                self.assertFalse(InstrumentManager._recoverable_read_error(raised.exception))
        self.device.SetTemperature.assert_not_called()
        self.device.GetPPMSItem.return_value = (0, 18)
        self.assertEqual(qd.read_status()["value"], 18)
        self.factory.assert_called_once()

    def test_bad_configuration_precedes_connection(self):
        for qd in (
            self.driver(("temperature", "angle"), motor_rates="60:3"),
            self.driver(("angle",), motor_rates="invalid"),
            self.driver(("angle",), motor_rates="60:15"),
            self.driver(("angle",), motor_rates="30:1"),
            self.driver(("angle",), motor_rates="60:2,60:3"),
            self.driver(("angle",), platform="MPMS3"),
            self.driver(temperature_source="PPMS probe item"),
            self.driver(platform="MPMS3", field_mode="Persistent"),
            self.driver(platform="MPMS3", temperature_source="PPMS verified $ALT_TEMP"),
        ):
            with self.assertRaises(InstrumentError) as raised:
                qd.open()
            self.assertEqual(raised.exception.code, "QD_CONFIG")
        self.factory.assert_not_called()

    def test_alt_temp_and_independent_moving_flags(self):
        qd = self.driver(("field", "temperature", "angle"), motor_rates="60:3",
                         temperature_source="PPMS verified $ALT_TEMP")
        self.device.GetTemperature.return_value = (0, 32, 5)
        self.responses["$MOVE?"] = "1200,2400,0,0"
        qd.open()
        status = qd.read_status()
        self.assertEqual(status["value"], -500)
        self.assertEqual(status["auxiliary"]["temperature"], 32)
        self.device.GetPPMSItem.assert_not_called()
        self.assertTrue(status["controls"]["field"]["ready"])
        self.assertFalse(status["controls"]["temperature"]["ready"])
        self.assertTrue(status["controls"]["angle"]["moving"])
        self.assertEqual(status["controls"]["angle"]["target"], 24)

    def test_mpms3_local_temperature_field_no_ppms_calls(self):
        qd = self.driver(platform="MPMS3", remote=False)
        qd.open()
        self.factory.assert_called_once_with(3, False, "127.0.0.1", 11000)
        self.assertTrue(qd.read_status()["controls"]["field"]["use_commanded_target"])
        qd.set_target(-350, 1200, control="field")
        qd.set_target(7.5, 2, control="temperature")
        self.device.SetField.assert_called_once_with(-350, 20, 0, 1)
        self.device.SetTemperature.assert_called_once_with(7.5, 2, 1)
        self.assertNotIn("target", qd.read_status()["controls"]["field"])
        self.device.GetField.return_value = (0, 120, 6)
        self.assertEqual(qd.hold(control="field"), {"target": 120, "rate": 600})
        self.device.SetField.assert_called_with(120, 10, 1, 1)
        for operation in (lambda: qd.hold(control="angle"),
                          lambda: qd.set_target(0, 60, control="angle")):
            with self.assertRaises(InstrumentError):
                operation()
        qd.close()
        qd.open()
        self.assertTrue(qd.read_status()["controls"]["field"]["use_commanded_target"])
        self.device.SendPPMSCommand.assert_not_called()
        self.device.GetPPMSItem.assert_not_called()

    def test_motor_codes_hold_and_readback(self):
        qd = self.rotator()
        qd.open()
        self.responses["MOVE 45 0 5"] = ""
        self.responses["$MOVE?"] = "1210,4500,0,0"
        qd.set_target(45, 30, control="angle")
        self.responses["MOVE 12.1 0 3"] = ""
        self.responses["$MOVE?"] = "1210,1210,0,0"
        qd.hold(control="angle")
        writes = [c.args[0] for c in self.device.SendPPMSCommand.call_args_list
                  if c.args[0].startswith("MOVE ")]
        self.assertEqual(writes, ["MOVE 45 0 5", "MOVE 12.1 0 3"])
        with self.assertRaisesRegex(InstrumentError, "reports target"):
            qd.set_target(45, 30, control="angle")

    def test_reject_invalid_or_unmapped_rate_and_out_of_range_targets(self):
        qd = self.rotator()
        qd.open()
        for key, target, rate in (
            ("field", 70001, 100), ("temperature", 0, 1), ("angle", 361, 60),
            ("field", 0, 6001), ("angle", 45, 45), ("temperature", math.nan, 1),
            ("temperature", 2, 0), ("field", 1, math.inf),
        ):
            with self.assertRaises(SafetyViolation):
                qd.set_target(target, rate, control=key)
        self.device.SetTemperature.assert_not_called()
        self.device.SetField.assert_not_called()

    def test_ppms_writes_use_framework_targets_without_setpoint_queries(self):
        qd = self.driver(field_mode="Persistent", field_approach="NoOvershoot")
        qd.open()
        qd.set_target(-1000, 300, control="field")
        qd.set_target(35, 2, control="temperature")
        self.device.SetField.assert_called_once_with(-1000, 5, 1, 0)
        self.device.SetTemperature.assert_called_once_with(35, 2, 1)
        status = qd.read_status()
        self.assertEqual(status["value"], 31.25)
        self.assertEqual(status["auxiliary"]["field"], -500)
        self.device.SendPPMSCommand.assert_not_called()

    def test_bad_frames_and_status_do_not_reconnect(self):
        qd = self.rotator()
        qd.open()
        for key, bad in (("MOVECFG?", "1,nan,0,0"), ("$MOVE?", "---")):
            with patch.dict(self.responses, {key: bad}), self.assertRaises(InstrumentError) as raised:
                qd.read_status()
            self.assertFalse(InstrumentManager._recoverable_read_error(raised.exception))
        for response in [(0, 4, 15), (0, 4, 0), (2, 4, 1), (0, math.nan, 4)]:
            self.device.GetField.return_value = response
            with self.assertRaises(InstrumentError) as raised:
                qd.read_status()
            self.assertFalse(InstrumentManager._recoverable_read_error(raised.exception))
        self.factory.assert_called_once()

    def test_lost_connection_vs_invalid_dotnet_conversion(self):
        qd = self.driver()
        qd.open()
        self.device.GetField.side_effect = ClrFailure("System.FormatException")
        with self.assertRaises(ClrFailure):
            qd.read_status()
        self.device.GetField.side_effect = ClrFailure("System.Net.Sockets.SocketException")
        with self.assertRaises(InstrumentError) as raised:
            qd.read_status()
        self.assertTrue(InstrumentManager._recoverable_read_error(raised.exception))

    def test_write_timeout_is_uncertain_and_never_replayed(self):
        qd = self.driver(("temperature",))
        qd.open()
        self.device.SetTemperature.side_effect = ClrFailure("System.TimeoutException")
        with self.assertRaises(InstrumentError) as raised:
            qd.set_target(35, 1, control="temperature")
        self.assertTrue(InstrumentManager._uncertain_write_error(raised.exception))
        self.device.SetTemperature.assert_called_once()

    def test_lost_angle_confirmation_never_replays_move(self):
        qd = self.rotator()
        qd.open()
        commands = self.device.SendPPMSCommand
        commands.reset_mock()
        commands.side_effect = [
            (0, self.responses["MOVECFG?"], ""),
            (0, self.responses["$MOVE?"], ""),
            (0, "", ""),
            ClrFailure("System.TimeoutException"),
        ]
        with self.assertRaises(InstrumentError) as raised:
            qd.set_target(45, 30, control="angle")
        self.assertTrue(InstrumentManager._uncertain_write_error(raised.exception))
        self.assertEqual([call.args[0] for call in commands.call_args_list],
                         ["MOVECFG?", "$MOVE?", "MOVE 45 0 5", "MOVECFG?"])
