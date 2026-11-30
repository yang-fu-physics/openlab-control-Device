from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import struct
import sys
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CORE_SRC = ROOT.parent / "OpenLabControl" / "src"
if CORE_SRC.is_dir():
    sys.path.insert(0, str(CORE_SRC))
sys.path.insert(0, str(ROOT / "instruments"))

from labcontrol.instruments.base import InstrumentError  # noqa: E402
from labcontrol.instruments.manifest import (  # noqa: E402
    load_instrument_manifest,
)
from zlan_6408_compressor.backend import (  # noqa: E402
    ZlanRelayController,
)
from zlan_6408_compressor.zlan_6408 import (  # noqa: E402
    ModbusTcpTransport,
    ZlanProtocolError,
    tcp_endpoint,
)


def _frame(
    transaction_id: int,
    pdu: bytes,
    unit_id: int = 1,
) -> bytes:
    return struct.pack(
        ">HHHB",
        transaction_id,
        0,
        len(pdu) + 1,
        unit_id,
    ) + pdu


class FakeSocket:
    def __init__(self, responses: bytes) -> None:
        self.responses = bytearray(responses)
        self.sent: list[bytes] = []
        self.timeout: float | None = None
        self.closed = False

    def settimeout(self, value: float) -> None:
        self.timeout = value

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def recv(self, size: int) -> bytes:
        result = bytes(self.responses[:size])
        del self.responses[:size]
        return result

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    def __init__(
        self, outputs: tuple[bool, ...] = (False,) * 8,
        inputs: tuple[bool, ...] = (False,) * 8,
    ) -> None:
        self.outputs = outputs
        self.inputs = inputs
        self.reads: list[int] = []
        self.input_reads: list[int] = []
        self.writes: list[tuple[int, bool]] = []
        self.closed = False
        self.write_error: Exception | None = None
        self.output_read_error: Exception | None = None

    def read_inputs(self, count: int) -> tuple[bool, ...]:
        self.input_reads.append(count)
        return self.inputs[:count]

    def read_outputs(self, count: int) -> tuple[bool, ...]:
        self.reads.append(count)
        if self.output_read_error is not None:
            raise self.output_read_error
        return self.outputs[:count]

    def write_output(self, channel: int, enabled: bool) -> None:
        self.writes.append((channel, enabled))
        if self.write_error is not None:
            raise self.write_error

    def close(self) -> None:
        self.closed = True


def _config(**overrides) -> SimpleNamespace:
    return SimpleNamespace(
        id="compressor",
        operation_timeout_seconds=30.0,
        extras={
            "host": "192.168.1.20",
            "port": 502,
            "io_timeout_seconds": 1.0,
            "unit_id": 1,
            "output_count": "4",
            "on_channels": ["DO1"],
            "off_channels": ["DO1"],
            "step_delay_seconds": 0.0,
            "status_conditions": [],
            **overrides,
        },
    )


class ZlanProtocolTests(unittest.TestCase):
    def test_closed_socket_is_a_communication_error(self) -> None:
        socket = FakeSocket(b"")
        transport = ModbusTcpTransport(
            "tcp://192.168.1.20:502", 1.0, 1, lambda *_: socket,
        )
        with self.assertRaises(ConnectionError):
            transport.read_outputs(4)

    def test_tcp_endpoint_requires_internal_transport_address_format(self) -> None:
        self.assertEqual(
            tcp_endpoint("tcp://192.168.1.20:502"),
            ("192.168.1.20", 502),
        )
        self.assertEqual(
            tcp_endpoint("tcp://[2001:db8::1]:502"),
            ("2001:db8::1", 502),
        )
        for address in (
            "192.168.1.20:502",
            "tcp://192.168.1.20",
            "tcp://user@192.168.1.20:502",
            "tcp://192.168.1.20:502/path",
        ):
            with self.subTest(address=address):
                with self.assertRaises(ValueError):
                    tcp_endpoint(address)

    def test_reads_do_coils_only_with_modbus_tcp_function_01(self) -> None:
        socket = FakeSocket(_frame(1, b"\x01\x01\xc0"))
        endpoints: list[tuple[tuple[str, int], float]] = []

        def factory(endpoint, timeout):
            endpoints.append((endpoint, timeout))
            return socket

        transport = ModbusTcpTransport(
            "tcp://192.168.1.20:502",
            1.5,
            1,
            factory,
        )
        self.assertEqual(socket.timeout, 1.5)
        self.assertEqual(transport.read_outputs(8), (False,) * 6 + (True, True))
        self.assertEqual(
            socket.sent,
            [_frame(1, b"\x01\x00\x10\x00\x08")],
        )
        self.assertEqual(
            endpoints,
            [(('192.168.1.20', 502), 1.5)],
        )

    def test_reads_di_at_zero_not_at_the_do_address(self) -> None:
        for count, bit in ((4, 0x08), (8, 0x80)):
            with self.subTest(count=count):
                socket = FakeSocket(_frame(1, bytes((1, 1, bit))))
                transport = ModbusTcpTransport(
                    "tcp://192.168.1.20:502", 1.0, 1, lambda *_: socket,
                )
                self.assertEqual(transport.read_inputs(count), (False,) * (count - 1) + (True,))
                self.assertEqual(socket.sent, [_frame(1, struct.pack(">BHH", 1, 0, count))])

    def test_writes_do1_and_requires_the_exact_echo(self) -> None:
        on = b"\x05\x00\x10\xff\x00"
        off = b"\x05\x00\x10\x00\x00"
        socket = FakeSocket(_frame(1, on) + _frame(2, off))
        transport = ModbusTcpTransport(
            "tcp://192.168.1.20:502",
            1.0,
            1,
            lambda _endpoint, _timeout: socket,
        )

        transport.write_output(1, True)
        transport.write_output(1, False)

        self.assertEqual(
            socket.sent,
            [_frame(1, on), _frame(2, off)],
        )

        mismatch = FakeSocket(
            _frame(1, b"\x05\x00\x10\x00\x00")
        )
        mismatched_transport = ModbusTcpTransport(
            "tcp://192.168.1.20:502",
            1.0,
            1,
            lambda _endpoint, _timeout: mismatch,
        )
        with self.assertRaises(ZlanProtocolError):
            mismatched_transport.write_output(1, True)

    def test_do7_and_do8_use_their_own_addresses(self) -> None:
        steps = [
            (7, True, b"\x05\x00\x16\xff\x00"),
            (8, True, b"\x05\x00\x17\xff\x00"),
            (8, False, b"\x05\x00\x17\x00\x00"),
            (7, False, b"\x05\x00\x16\x00\x00"),
        ]
        frames = [_frame(index, pdu) for index, (_, _, pdu) in enumerate(steps, 1)]
        socket = FakeSocket(b"".join(frames))
        transport = ModbusTcpTransport(
            "tcp://192.168.1.20:502", 1.0, 1, lambda *_: socket,
        )
        for channel, enabled, _ in steps:
            transport.write_output(channel, enabled)
        self.assertEqual(socket.sent, frames)


class ZlanBackendTests(unittest.TestCase):
    def test_unconfigured_status_checks_connection_without_showing_on_or_off(self) -> None:
        transport = FakeTransport(outputs=(True, False, False, False))
        endpoints: list[tuple[str, float, int]] = []

        def transport_factory(address, timeout, unit_id):
            endpoints.append((address, timeout, unit_id))
            return transport

        controller = ZlanRelayController(
            _config(),
            transport_factory,
        )

        controller.open()
        self.assertEqual(
            endpoints,
            [("tcp://192.168.1.20:502", 1.0, 1)],
        )
        self.assertEqual(controller.read_status(), {"value": None})
        self.assertEqual(transport.reads, [4, 4])
        self.assertEqual(transport.input_reads, [])
        self.assertEqual(transport.writes, [])

        controller.close()
        self.assertTrue(transport.closed)
        self.assertEqual(transport.writes, [])

    def test_actions_run_in_configured_order_with_delay_between_steps(self) -> None:
        transport = FakeTransport()
        controller = ZlanRelayController(
            _config(output_count="8", on_channels=["DO7", "DO8"],
                    off_channels=["DO8", "DO7"], step_delay_seconds=0.3),
            lambda _address, _timeout, _unit_id: transport,
        )
        controller.open()

        delays = []
        with patch("zlan_6408_compressor.backend.sleep",
                   side_effect=lambda delay: delays.append((delay, list(transport.writes)))):
            controller.execute_sequence_command("compressor_on")
            controller.execute_sequence_command("compressor_off")
        self.assertEqual(transport.writes, [(7, True), (8, True), (8, False), (7, False)])
        self.assertEqual(delays, [
            (0.3, [(7, True)]),
            (0.3, [(7, True), (8, True), (8, False)]),
        ])
        self.assertEqual(controller.read_status(), {"value": None})

    def test_status_and_supports_either_group_or_both(self) -> None:
        for di, do in ((["DI2", "DI4"], []), ([], ["DO2", "DO4"]), (["DI2"], ["DO4"])):
            with self.subTest(di=di, do=do):
                transport = FakeTransport(
                    inputs=(False, True, False, True),
                    outputs=(False, True, False, True),
                )
                controller = ZlanRelayController(
                    _config(status_conditions=di + do), lambda *_: transport,
                )
                controller.open()
                self.assertEqual(controller.read_status(), {"value": 1.0})
                if do:
                    transport.outputs = (False, True, False, False)
                else:
                    transport.inputs = (False, True, False, False)
                self.assertEqual(controller.read_status(), {"value": 0.0})
                self.assertEqual(transport.input_reads, [4, 4, 4] if di else [])
                self.assertEqual(transport.reads, [4, 4, 4] if do else [])
                self.assertEqual(transport.writes, [])

    def test_failed_status_read_is_not_off_even_when_another_condition_is_false(self) -> None:
        transport = FakeTransport()
        controller = ZlanRelayController(
            _config(status_conditions=["DI1", "DO1"]), lambda *_: transport,
        )
        controller.open()
        transport.output_read_error = TimeoutError("DO reply timed out")
        with self.assertRaisesRegex(InstrumentError, "DO reply timed out") as error:
            controller.read_status()
        self.assertEqual(error.exception.code, "ZLAN_STATUS_READ_FAILED")

    def test_invalid_status_and_write_responses_do_not_close_or_reconnect(self) -> None:
        transport = FakeTransport()
        controller = ZlanRelayController(_config(), lambda *_: transport)
        controller.open()
        transport.output_read_error = ZlanProtocolError("invalid status")
        with self.assertRaises(InstrumentError) as caught:
            controller.read_status()
        self.assertEqual(caught.exception.code, "ZLAN_INVALID_RESPONSE")
        self.assertFalse(transport.closed)
        transport.output_read_error = None
        transport.write_error = ZlanProtocolError("invalid echo")
        with self.assertRaises(InstrumentError) as caught:
            controller.execute_sequence_command("compressor_on")
        self.assertEqual(caught.exception.code, "ZLAN_INVALID_RESPONSE")
        self.assertEqual(transport.writes, [(1, True)])
        self.assertFalse(transport.closed)
        self.assertEqual(controller.read_status(), {"value": None})

    def test_invalid_initial_status_is_not_a_connection_failure(self) -> None:
        transport = FakeTransport()
        transport.output_read_error = ZlanProtocolError("invalid status")
        controller = ZlanRelayController(_config(), lambda *_: transport)
        with self.assertRaises(InstrumentError) as caught:
            controller.open()
        self.assertEqual(caught.exception.code, "ZLAN_INVALID_RESPONSE")

    def test_mixed_status_io_budget_is_checked(self) -> None:
        with self.assertRaisesRegex(InstrumentError, "DI and DO status reads can take 30 s") as error:
            ZlanRelayController(_config(
                status_conditions=["DI1", "DO1"], io_timeout_seconds=15.0,
            ))
        self.assertEqual(error.exception.code, "INSTRUMENT_IO_TIMEOUT_TOO_HIGH")

    def test_status_condition_outside_selected_model_is_rejected_before_connecting(self) -> None:
        for channel in ("DI5", "DO8"):
            with self.subTest(channel=channel), self.assertRaisesRegex(
                ValueError, f"{channel} is outside the selected 4-channel ZLAN model",
            ):
                ZlanRelayController(_config(status_conditions=[channel]))

    def test_unconfirmed_step_stops_compressor_on_and_continues_compressor_off(self) -> None:
        first_on, second_on = FakeTransport(), FakeTransport()
        on_connections = iter((first_on, second_on))
        controller_on = ZlanRelayController(
            _config(output_count="8", on_channels=["DO7", "DO8"],
                    off_channels=["DO8", "DO7"]),
            lambda *_: next(on_connections),
        )
        controller_on.open()
        first_on.write_error = TimeoutError("no reply")
        with self.assertRaisesRegex(
            InstrumentError, "step 1 DO7 unconfirmed",
        ) as captured_on:
            controller_on.execute_sequence_command("compressor_on")
        self.assertEqual(captured_on.exception.code, "INSTRUMENT_WRITE_RESULT_UNKNOWN")
        self.assertEqual(first_on.writes, [(7, True)])
        self.assertTrue(first_on.closed)
        self.assertEqual(second_on.writes, [])

        first_off, second_off = FakeTransport(), FakeTransport()
        off_connections = iter((first_off, second_off))
        controller_off = ZlanRelayController(
            _config(output_count="8", on_channels=["DO7", "DO8"],
                    off_channels=["DO8", "DO7"]),
            lambda *_: next(off_connections),
        )
        controller_off.open()
        first_off.write_error = TimeoutError("no reply")
        with self.assertRaisesRegex(
            InstrumentError, "step 1 DO8 unconfirmed",
        ) as captured_off:
            controller_off.execute_sequence_command("compressor_off")
        self.assertEqual(captured_off.exception.code, "INSTRUMENT_WRITE_RESULT_UNKNOWN")
        self.assertEqual(first_off.writes, [(8, False)])
        self.assertTrue(first_off.closed)
        self.assertEqual(second_off.writes, [(7, False)])

    def test_invalid_endpoint_delay_and_relay_channels_fail_at_init(self) -> None:
        with self.assertRaises(ValueError):
            ZlanRelayController(_config(host=""))
        with self.assertRaises(ValueError):
            ZlanRelayController(_config(step_delay_seconds=-0.1))
        with self.assertRaises(ValueError):
            ZlanRelayController(_config(output_count="4", on_channels=["DO5"]))

    def test_impossible_step_budget_is_rejected_before_open(self) -> None:
        with self.assertRaisesRegex(InstrumentError, "91 s; must be less than 30 s") as error:
            ZlanRelayController(_config(
                output_count="8", on_channels=["DO7", "DO8"],
                io_timeout_seconds=30.0, step_delay_seconds=1.0,
            ))
        self.assertEqual(error.exception.code, "INSTRUMENT_IO_TIMEOUT_TOO_HIGH")

    def test_two_step_budget_can_exceed_ten_seconds_but_fit_thirty(self) -> None:
        ZlanRelayController(_config(
            output_count="8", on_channels=["DO7", "DO8"],
            io_timeout_seconds=5.0, step_delay_seconds=1.0,
        ))

    def test_manifest_selects_switch_panel_and_commands(self) -> None:
        instrument = ROOT / "instruments" / "zlan_6408_compressor"
        descriptor = load_instrument_manifest(instrument)
        self.assertTrue(descriptor.valid, descriptor.error)
        self.assertEqual(
            [command.label for command in descriptor.sequence_commands],
            ["Compressor On", "Compressor Off"],
        )
        with (instrument / "instrument.toml").open("rb") as handle:
            manifest = tomllib.load(handle)
        self.assertEqual(
            [field["id"] for field in manifest["config_fields"]],
            ["host", "port", "io_timeout_seconds", "unit_id", "output_count",
             "on_channels", "off_channels", "step_delay_seconds", "status_conditions"],
        )
        field = descriptor.config_field("status_conditions")
        self.assertTrue(field.allow_empty)
        self.assertEqual(
            field.options, tuple(f"{group}{channel}" for group in ("DI", "DO") for channel in range(1, 9)),
        )
        self.assertEqual(
            manifest["panels"],
            [
                {
                    "id": "compressor",
                    "label": "Compressor",
                    "template": "switch",
                    "reading": "compressor_state",
                    "commands": ["compressor_on", "compressor_off"],
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
