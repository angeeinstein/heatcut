import pytest

from heatcut.app.gcode import GcodeError, Heat, Home, MoveTo, Reader, Wait, read_lines
from heatcut.axes import Axis
from heatcut.config import MachineConfig


def test_moves_modes_and_feed(machine: MachineConfig) -> None:
    reader = Reader(machine)
    move = reader.read("g1 x300 a300.5 f600 ; comment")
    assert move == MoveTo({Axis.LEFT_X: 300, Axis.RIGHT_X: 300.5}, False, 10)
    assert reader.read("G91") is None
    assert reader.read("G1Z-5Y-5") == MoveTo({Axis.LEFT_Z: -5, Axis.RIGHT_Z: -5}, True, 10)
    assert reader.read("G90 G0 X5") == MoveTo({Axis.LEFT_X: 5}, False, None)
    assert reader.read("G1 F1200") is None and reader.speed == 20
    assert reader.read("  ") is None


def test_other_commands(machine: MachineConfig) -> None:
    reader = Reader(machine)
    assert reader.read("M3 S33") == Heat(33)
    assert reader.read("m5") == Heat(0)
    assert reader.read("G28") == reader.read("$H") == Home()
    assert reader.read("G4 P1.5") == Wait(1.5)


@pytest.mark.parametrize(
    "line",
    ["FOO", "X10", "G2 X10", "M3", "M3 S0", "G1", "G1 X", "G1 X1 X2", "G1 X10 F0", "G1 X10 S20"]
    + ["$X", "G0 G1 X10", "G4", "G28 X0", "M112", "G1 X1e3", "G1 X10 ?", "M3 S20 G1 X10"],
)
def test_nothing_doubtful_is_accepted(machine: MachineConfig, line: str) -> None:
    with pytest.raises(GcodeError):
        Reader(machine).read(line)


def test_a_refused_line_does_not_change_the_mode(machine: MachineConfig) -> None:
    reader = Reader(machine)
    with pytest.raises(GcodeError):
        reader.read("G91 M112")
    assert not reader.relative


def test_actions_name_the_wrong_line(machine: MachineConfig) -> None:
    assert len(read_lines(machine, ["G91", "G1 X5 A5", "", "M5"])) == 2
    with pytest.raises(GcodeError, match="Line 2"):
        read_lines(machine, ["M5", "G7"])
    with pytest.raises(GcodeError, match="nothing"):
        read_lines(machine, ["G90"])
