"""The controller board's job reader, in C, has to understand jobs exactly as HeatCut does."""

from __future__ import annotations

import ctypes
import math
import random
import re
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from heatcut.axes import Axis, AxisPosition
from heatcut.config import MachineConfig
from heatcut.jobs import Block, Circle, JobSpec, build_program, plan_job
from heatcut.simulator.errors import CommandError
from heatcut.simulator.gcode import Dwell, Move, SetHeater, check_power, read_jog, read_program

SOURCES = Path(__file__).parent.parent / "firmware" / "heatcut"
START = AxisPosition(left_x=5, right_z=5, left_z=5, right_x=5)
NOTHING, MOVE, DWELL, END, ERROR = range(5)
Four = ctypes.c_double * 4


class Limits(ctypes.Structure):
    _fields_ = [
        ("travel", ctypes.c_float * 4),
        ("span", ctypes.c_float),
        ("max_extension", ctypes.c_float),
        ("max_power", ctypes.c_float),
        ("max_stationary_hot", ctypes.c_float),
        ("homed", ctypes.c_bool),
    ]


class Store(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.c_void_p),
        ("size", ctypes.c_size_t),
        ("used", ctypes.c_size_t),
        ("lines", ctypes.c_uint32),
        ("overflow", ctypes.c_bool),
    ]


class ItemC(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int),
        ("line", ctypes.c_uint32),
        ("set_heater", ctypes.c_bool),
        ("power", ctypes.c_float),
        ("target", Four),
        ("rapid", ctypes.c_bool),
        ("inverse_time", ctypes.c_bool),
        ("feed", ctypes.c_float),
        ("duration", ctypes.c_float),
        ("error", ctypes.c_int),
        ("message", ctypes.c_char * 80),
    ]


class Reader(ctypes.Structure):
    _fields_ = [
        ("limits", ctypes.c_void_p),
        ("store", ctypes.c_void_p),
        ("at", ctypes.c_size_t),
        ("line", ctypes.c_uint32),
        ("position", Four),
        ("offset", Four),
        ("flags", ctypes.c_bool * 5),
        ("feed", ctypes.c_double),
        ("power_word", ctypes.c_double),
        ("spare", ctypes.c_byte * 256),
    ]


class Jog(ctypes.Structure):
    _fields_ = [("moves", ctypes.c_bool), ("target", Four), ("feed", ctypes.c_float)]


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> ctypes.CDLL:
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler:
        pytest.skip("needs a C compiler")
    target = tmp_path_factory.mktemp("firmware") / "job.so"
    options = "-shared -fPIC -O1 -Wall -Wextra -Werror".split()
    source = str(SOURCES / "heatcut_job.c")
    subprocess.run([compiler, *options, "-o", str(target), source, "-lm"], check=True)
    library = ctypes.CDLL(str(target))
    library.hc_crc32.restype = ctypes.c_uint32
    library.hc_crc32.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
    return library


class Board:
    def __init__(self, library: ctypes.CDLL, config: MachineConfig) -> None:
        self.library = library
        self.axes = [
            next(axis for axis, name in config.gcode_letters.items() if name == letter)
            for letter in "XYZA"
        ]
        travel = [config.axis(axis).max_position.value for axis in self.axes]
        self.limits = Limits(
            (ctypes.c_float * 4)(*travel),
            config.wire.span.value,
            config.wire.max_extension.value,
            config.heater.max_power.value,
            config.heater.max_stationary_hot.value,
            True,
        )

    def order(self, position: AxisPosition) -> list[float]:
        return [position[axis] for axis in self.axes]

    def read(self, gcode: str, start: AxisPosition) -> list[tuple[object, ...]]:
        """The same form as `expected`."""
        memory = ctypes.create_string_buffer(len(gcode) * 4 + 1000)
        store = Store(ctypes.cast(memory, ctypes.c_void_p), len(memory), 0, 0, False)
        self.library.hc_store_clear(ctypes.byref(store))
        for text in gcode.splitlines():
            self.library.hc_store_line(ctypes.byref(store), text.encode())
        assert not store.overflow
        begin = Four(*self.order(start))
        checked = ItemC()
        verdict = self.library.hc_check(
            ctypes.byref(self.limits), ctypes.byref(store), begin, ctypes.byref(checked)
        )
        if verdict == ERROR:
            return [("error", checked.line, checked.error)]
        reader, item = Reader(), ItemC()
        self.library.hc_reader_init(
            ctypes.byref(reader), ctypes.byref(self.limits), ctypes.byref(store), begin
        )
        result: list[tuple[object, ...]] = []
        position = self.order(start)
        while (kind := self.library.hc_next(ctypes.byref(reader), ctypes.byref(item))) != END:
            assert kind != ERROR, item.message
            if item.set_heater:
                result.append(("heater", item.line, item.power))
            if kind == DWELL:
                result.append(("dwell", item.line, item.duration))
            elif kind == MOVE:
                length = math.dist(position, item.target)
                position = list(item.target)
                speed = (length * item.feed if item.inverse_time else item.feed) / 60
                if length > 1e-4:
                    result.append(
                        ("move", item.line, *position, 0 if item.rapid else speed, item.power)
                    )
        return result

    def expected(
        self, config: MachineConfig, gcode: str, start: AxisPosition
    ) -> list[tuple[object, ...]]:
        try:
            items = read_program(config, gcode, start)
        except CommandError as error:
            return [("error", error.line, int(error.code))]
        result: list[tuple[object, ...]] = []
        for item in items:
            match item:
                case SetHeater():
                    result.append(("heater", item.line, item.power))
                case Dwell():
                    result.append(("dwell", item.line, item.duration))
                case Move() if math.dist(self.order(item.start), self.order(item.end)) > 1e-4:
                    target = self.order(item.end)
                    result.append(("move", item.line, *target, item.speed or 0, item.power))
        return result

    def compare(self, config: MachineConfig, gcode: str, start: AxisPosition = START) -> bool:
        """Whether the job is a good one. Fails if the two disagree."""
        expected, found = self.expected(config, gcode, start), self.read(gcode, start)
        place: list[object] = list(self.order(start))
        assert len(expected) == len(found), (expected[-1:], found[-1:], gcode)
        for wanted, got in zip(expected, found, strict=True):
            assert wanted[:2] == got[:2], (wanted, got, gcode)
            if wanted[0] == "move":  # positions first, and the speed as exactly as those allow
                assert wanted[2:6] == pytest.approx(got[2:6], abs=2e-4), (wanted, got)
                exact = 1e-5 + 2e-4 / math.dist(wanted[2:6], place)  # type: ignore[arg-type]
                assert wanted[6] == pytest.approx(got[6], rel=exact), (wanted, got)
                place = list(wanted[2:6])
            assert wanted[-1] == pytest.approx(got[-1], rel=1e-6), (wanted, got, gcode)
        return not (expected and expected[0][0] == "error")


@pytest.fixture
def board(library: ctypes.CDLL, machine: MachineConfig) -> Board:
    return Board(library, machine)


@pytest.mark.parametrize(
    "gcode",
    [
        "",
        "%\nG21 G90\nM2\nrubbish after the end",
        "G1 X10",  # no feed
        "G93 G1 X10 F6\nX12",  # inverse time needs F on every line
        "G1 X10 F600\nG93 G1 X12 F6\nG94 X14",  # the feed is gone after G93
        "G1 X10 F0",
        "G1 X10 F-5",
        "G0 X-0.1",
        "G0 X-0.001",
        "M3 S51",
        "M3 S-1",
        "M3 S30\nG4 P60\nG1 X10 F600\nG4 P5\nG4 P5.1",
        "M3 S30\nM5\nG1 X10 F600\nG4 P100",
        "G4",
        "G4 P-1",
        "G4 P1 X3",
        "P1",
        "M3 X10",
        "M3 M5",
        "G0 G1 X10",
        "G90 G91",
        "X1 X2",
        "G2 X10",
        "G1.5 X1",
        "M8",
        "T1",
        "G1 X",
        "G1 X--5",
        "G1 X1e3",
        "g1 x 10 f 600 (a remark) a10 ; and more",
        "G1 (not closed X10",
        "G1 X10(a)A10 F600",
        "N10 G0 X.5\nN20 X5.\nN30 X+7.25",
        "G92 X0\nG0 X10\nG92.1\nG0 X10",
        "G92",
        "G92.1 X1",
        "G91 G0 X10 A10\nX10 A10\nG90 X10 A10",
        "M3 S30\nS20\nS40 G1 X10 F600\nM5 S10\nS20\nM3",
        "M30 X1",
        "M2",
        "G0 X500 A5",  # too far apart
        "G0 X1E",
        "$H",
        "\t G0\tX10 \t",
    ],
)
def test_single_cases(board: Board, machine: MachineConfig, gcode: str) -> None:
    board.compare(machine, gcode)


def test_real_jobs(board: Board, machine: MachineConfig) -> None:
    block = Block(x=60, length=60, height=50, width=600)
    for diameter in (5, 17.3, 30):
        spec = JobSpec(name="Disc", shape=Circle(diameter=diameter), block=block, speed=8, power=33)
        assert board.compare(machine, build_program(plan_job(spec, machine), machine).gcode)


def _line(rng: random.Random, wild: float) -> str:
    """A line that may appear in a job, or with the probability `wild` nearly anything."""
    if rng.random() < wild:
        words = [
            rng.choice(["G", "M", "X", "Y", "Z", "A", "F", "S", "P", "N", "Q", "(", ")", ";", "%"])
            + rng.choice(["", "0", "1", "2", "3", "4", "5", "90", "91", "92", "92.1", "93", "94"])
            + rng.choice(["", " ", ".", "-", "5", ".25"])
            for _ in range(rng.randrange(1, 6))
        ]
        text = rng.choice(["", " "]).join(words)
        # The board refuses a remark inside a number, which HeatCut reads as if it was not there
        return re.sub(r"(?<=[\d.])(\s*\([^()]*\)\s*)(?=[\d.])", r"\1X", text)
    x, z = rng.uniform(0, 1990), rng.uniform(0, 490)
    values = (x, z + rng.uniform(-5, 5), z, x + rng.uniform(-5, 5))
    digits = rng.randrange(5)
    axes = "".join(
        f" {letter}{min(max(value, 0), 490 if letter in 'YZ' else 1990):.{digits}f}"
        for letter, value in zip("XYZA", values, strict=True)
    )
    match rng.randrange(12):
        case 0:
            return f"M3 S{rng.uniform(0, 50):.{digits}f}"
        case 1:
            return rng.choice(["M5", "G90", "G94", "G21", "", "; remark", "%", "S20", "G92.1"])
        case 2:
            return f"G4 P{rng.uniform(0, 5):.2f}"
        case 3:
            return "G0" + axes
        case 4:
            return f"G93 G1{axes} F{rng.uniform(0.1, 90):.3f}"
        case 5:
            step = f"{rng.uniform(-3, 3):.3f}"
            return f"G91 G94 G1 X{step} A{step} F300"
        case _:
            return f"N{rng.randrange(10**5)} G90 G94 G1{axes} F{rng.uniform(1, 900):.1f} S30"


def test_random_jobs(board: Board, machine: MachineConfig) -> None:
    rng = random.Random(1)
    good = 0
    for number in range(4000):
        wild = 0 if number % 2 else 0.1
        lines = [_line(rng, wild) for _ in range(rng.randrange(1, 40))]
        good += board.compare(machine, "\n".join(lines))
    assert 1000 < good < 3500  # both kinds were tried


@pytest.mark.parametrize("homed", [True, False])
def test_jogs(board: Board, machine: MachineConfig, homed: bool) -> None:
    board.limits.homed = homed
    rng = random.Random(2)
    outcomes = set()
    for _ in range(3000):
        words = [
            rng.choice(["G91", "G90", "G21", "X", "Y", "Z", "A", "X", "A", "S5", "G1", "Q1"])
            for _ in range(rng.randrange(1, 5))
        ]
        size = rng.choice([1, 20, 300])
        text = " ".join(
            word if word[1:] else f"{word}{rng.uniform(-size, size):.3f}" for word in words
        )
        if rng.random() < 0.2:
            text = f"G91 X{size} A{rng.choice([size, size, size + 1])} Y-{size} Z-{size}"
        text += rng.choice([" F600", " F600", " F600", "", " F0", " F-1", "F12.5"])
        jog, message = Jog(), ctypes.create_string_buffer(80)
        code = board.library.hc_read_jog(
            ctypes.byref(board.limits),
            text.encode(),
            Four(*board.order(START)),
            ctypes.byref(jog),
            message,
        )
        try:
            move = read_jog(machine, text, START, homed)
        except CommandError as error:
            assert code == error.code, (text, message.value, error.message)
        else:
            assert code == 0, (text, message.value)
            assert jog.moves == (move is not None), text
            if move:
                assert list(jog.target) == pytest.approx(board.order(move.end), abs=2e-4), text
                assert move.speed and jog.feed / 60 == pytest.approx(move.speed), text
        outcomes.add(code)
    board.limits.homed = True
    assert outcomes >= {0, 1, 15 if homed else 46, 22, 39}


def test_heater_lines(board: Board, machine: MachineConfig) -> None:
    for text, power in (("M3 S30", 30), ("M5", 0), ("m3s12.5", 12.5), ("M3 S0", 0), ("M3 S50", 50)):
        found, message = ctypes.c_float(), ctypes.create_string_buffer(80)
        assert board.library.hc_read_heater(text.encode(), ctypes.byref(found), message) == 0, text
        assert found.value == power
        check_power(machine, power)
    for text in ("G0 X1", "M3", "M5 X1", "M3 S30 G1", "M3 S", "S30", "", "M3 M5 S1"):
        found, message = ctypes.c_float(), ctypes.create_string_buffer(80)
        assert board.library.hc_read_heater(text.encode(), ctypes.byref(found), message) != 0, text


def test_checksum(library: ctypes.CDLL) -> None:
    data = random.Random(3).randbytes(5000)
    assert library.hc_crc32(0, data, len(data)) == zlib.crc32(data)
    half = library.hc_crc32(0, data, 2000)
    assert library.hc_crc32(half, data[2000:], 3000) == zlib.crc32(data)


def test_axes_are_named_as_the_firmware_expects(machine: MachineConfig) -> None:
    assert machine.gcode_letters == {
        Axis.LEFT_X: "X",
        Axis.RIGHT_Z: "Y",
        Axis.LEFT_Z: "Z",
        Axis.RIGHT_X: "A",
    }
