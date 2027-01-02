import math
import re

import pytest
from simulator_client import Client, homed, largest_difference

from heatcut.axes import Axis, AxisPosition
from heatcut.config import load_machine_config
from heatcut.simulator.controller import Controller, State
from heatcut.simulator.errors import AlarmCode
from heatcut.simulator.examples import rectangle

HOT_JOB = "G21 G90 G94\nM3 S30\nG4 P2\nG1 X100 A100 F300\nG1 X300 A300\nM5"


def status(client: Client) -> str:
    return client.byte("?")[-1]


# --- Homing and limits ---


@pytest.mark.parametrize("seed", range(12))
def test_homing_ends_square_from_random_misalignment(seed: int) -> None:
    client = Client(seed)
    before = client.controller.mechanics.position
    assert abs(before.left_x - before.right_x) > 0
    client.home()
    assert client.state is State.IDLE
    assert client.controller.position == AxisPosition.square(5, 3)
    true = client.controller.mechanics.position
    assert abs(true.left_x - true.right_x) < 0.2
    assert abs(true.left_z - true.right_z) < 0.2
    assert not client.controller.mechanics.wire_broken


def test_homing_starts_on_the_switches_too() -> None:
    client = homed()
    assert client.send("$J=G90 X0 A0 Z0 Y0 F300") == "ok"
    client.wait_for(State.IDLE)
    assert "Pn:XYZA" in status(client)
    client.home()
    assert client.state is State.IDLE


@pytest.mark.parametrize("axis", list(Axis))
def test_switch_that_never_triggers_ends_in_an_alarm(axis: Axis) -> None:
    client = Client()
    client.controller.mechanics.stuck_switches[axis] = False
    client.home()
    assert client.state is State.ALARM
    assert client.controller.alarm == AlarmCode.SWITCH_NOT_FOUND


@pytest.mark.parametrize("axis", list(Axis))
def test_switch_that_is_always_on_ends_in_an_alarm(axis: Axis) -> None:
    client = Client()
    client.controller.mechanics.stuck_switches[axis] = True
    client.home()
    assert client.controller.alarm == AlarmCode.SWITCH_NOT_RELEASED
    assert not client.controller.mechanics.wire_broken


def test_what_is_refused_before_homing() -> None:
    client = Client()
    assert client.send("$J=G91 X1 F60") == "error:46"
    assert client.upload(rectangle()) == "ok"
    assert client.send("$F=job.nc") == "error:46"
    assert client.send("$X") == "error:46"


@pytest.mark.parametrize(
    "line", ["G1 X2100 A2100 F500", "G1 Z-10 F500", "G1 X500 F500", "G0 X100 A100 Y501"]
)
def test_job_outside_the_limits_is_rejected_before_motion(line: str) -> None:
    client = homed()
    assert client.upload(f"G90 G94\nG1 X50 A50 F500\n{line}") == "error:15"
    assert "line 3" in client.messages[-1]
    assert client.send("$F=job.nc") == "error:84"


def test_jog_checks_limits_and_tower_distance() -> None:
    client = homed()
    assert client.send("$J=G91 X-10 A-10 F600") == "error:15"
    assert client.send("$J=G91 X400 F600") == "error:15"
    assert client.send("$J=G91 G21 X100 A100 F600") == "ok"
    assert client.send("$J=G91 X1 F600") == "error:8"
    client.wait(1)
    client.byte(0x85)
    client.wait_for(State.IDLE)
    assert 5 < client.controller.position.left_x < 30
    assert len(client.controller.homed) == 4


def test_lost_steps_are_invisible_until_homed_again() -> None:
    client = homed()
    client.send("$J=G90 X100 A100 F1200")
    client.wait_for(State.IDLE)
    before = status(client)
    client.controller.mechanics.lose_steps(Axis.LEFT_X, -4)
    assert status(client) == before
    assert client.controller.mechanics.position.left_x == pytest.approx(96)
    client.home()
    true = client.controller.mechanics.position
    assert largest_difference(client.controller.position, true) < 1e-6


# --- Heater safety ---


def test_heater_follows_the_job_and_ends_off() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(1)
    assert client.controller.heater_power == 30
    client.wait_for(State.IDLE)
    assert client.controller.heater_power == 0


def test_power_changes_during_motion_without_stopping() -> None:
    client = homed()
    client.start("G90 G94\nM3 S20\nG1 X50 A50 F600\nG1 X100 A100 S30\nM5")
    client.speeds.clear()
    client.wait(5)
    assert client.controller.heater_power == 20
    client.wait(4)
    assert client.controller.heater_power == 30
    assert min(client.speeds[10:]) == pytest.approx(10)


def test_pause_turns_the_heater_off_and_resume_reheats() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(5)
    client.byte("!")
    assert status(client).startswith("<Hold:1|")
    client.wait_for(State.PAUSED)
    assert "|HC:0.0,0.00,0.000,0|" in status(client)
    held_at = client.controller.position
    client.byte("~")
    client.wait(2.5)
    report = status(client)
    assert report.startswith("<Hold:0|")
    assert re.search(r"\|HC:30\.0,[\d.]+,[\d.]+,1\|", report)
    assert client.controller.position == held_at
    client.wait(1)
    assert client.state is State.RUNNING
    client.wait_for(State.IDLE)
    assert client.controller.position.left_x == 300


def test_pause_during_a_dwell_and_during_reheating() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(1)
    client.byte("!")
    client.wait(0.1)
    assert client.state is State.PAUSED
    client.byte("~")
    client.wait(1)
    client.byte("!")
    assert client.state is State.PAUSED
    assert client.controller.heater_power == 0
    client.byte("~")
    client.wait_for(State.IDLE)
    assert client.controller.position.left_x == 300


def test_lost_connection_pauses_the_job() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(5)
    for _ in range(40):
        client.byte("?")
        client.wait(0.05, heartbeat=False)
    assert client.state is State.PAUSED
    assert client.controller.heater_power == 0
    client.byte("~")
    client.wait(5, heartbeat=False)
    assert client.state is State.PAUSED
    client.byte("~")
    client.wait_for(State.IDLE)


def test_lost_connection_turns_the_manual_heater_off() -> None:
    client = homed()
    assert client.send("M3 S51") == "error:39"
    assert client.send("M3 S20") == "ok"
    client.wait(1)
    assert client.controller.heater_power == 20
    client.wait(1.2, heartbeat=False)
    assert client.controller.heater_power == 0


def test_heater_off_also_works_while_jogging() -> None:
    for switch_off in ("M5\n", "\x19"):
        client = homed()
        client.controller.receive(b"\xc0")
        client.send("M3 S20")
        client.send("$J=G91 X100 A100 F600")
        client.wait(1)
        client.controller.receive(switch_off.encode())
        assert client.controller.heater_power == 0
        client.wait_for(State.IDLE)


def test_stop_drops_the_job_but_keeps_the_position() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(5)
    client.byte(0x19)
    assert client.controller.heater_power == 0
    client.wait_for(State.IDLE)
    assert "H:1,15" in status(client)
    assert "HCJ" not in status(client)
    assert 5 < client.controller.position.left_x < 100


@pytest.mark.parametrize("when", ["job", "pausing", "paused", "reheating"])
def test_hold_pauses_without_heat_and_the_job_can_go_on(when: str) -> None:
    config = load_machine_config()
    heater = config.heater
    warm = heater.pause_power_fraction.model_copy(update={"value": 0.5})
    config = config.model_copy(
        update={"heater": heater.model_copy(update={"pause_power_fraction": warm})}
    )
    undisturbed = homed()
    undisturbed.start(HOT_JOB)
    undisturbed.wait_for(State.IDLE)

    client = homed()
    client.controller.config = config
    client.start(HOT_JOB)
    client.wait(5)
    if when != "job":
        client.byte("!")
    if when in ("paused", "reheating"):
        client.wait_for(State.PAUSED)
        assert client.controller.heater_power > 0
    if when == "reheating":
        client.byte("~")
        client.wait(1)
    client.byte(0xC1)
    assert client.controller.heater_power == 0
    client.wait_for(State.PAUSED)
    client.wait(5)
    assert client.controller.heater_power == 0
    client.byte("~")
    client.wait_for(State.RUNNING)
    assert client.controller.heater_power > 0
    client.wait_for(State.IDLE)
    assert largest_difference(client.controller.position, undisturbed.controller.position) < 1e-6


def test_hold_stops_a_jog_and_heat_by_hand() -> None:
    client = homed()
    client.send("M3 S20")
    client.send("$J=G91 X100 A100 F600")
    client.wait(1)
    client.byte(0xC1)
    assert client.controller.heater_power == 0
    client.wait_for(State.IDLE)
    assert client.controller.position.left_x < 50


def test_wire_can_be_freed_before_homing() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(5)
    client.byte(0x9F)
    assert client.send("M3 S20") == "error:50"
    client.byte(0x18)
    before = client.controller.mechanics.position
    assert client.send("$J=G91 Z20 F600") == "error:46"  # would stretch the wire
    assert client.send("$J=G90 Z20 Y20 F600") == "error:46"
    assert client.send("$F=job.nc") == "error:46"
    assert client.send("M3 S20") == "ok"
    assert client.send("$J=G91 Z20 Y20 F600") == "ok"
    client.wait(1)
    assert status(client).startswith("<Jog|")
    client.wait_for(State.ALARM)
    assert status(client).startswith("<Alarm:11|")
    after = client.controller.mechanics.position
    assert after.left_z - before.left_z == pytest.approx(20)
    assert after.right_z - before.right_z == pytest.approx(20)
    assert client.controller.heater_power == 20
    client.wait(3, heartbeat=False)
    assert client.controller.heater_power == 0
    client.home()
    assert client.state is State.IDLE


@pytest.mark.parametrize("byte", [0x18, 0x9F])
@pytest.mark.parametrize("when", ["homing", "jog", "job", "pausing", "paused", "reheating"])
def test_reset_and_emergency_stop_work_in_every_state(byte: int, when: str) -> None:
    client = Client() if when == "homing" else homed()
    if when == "homing":
        client.send("$H")
        client.wait(1)
    elif when == "jog":
        client.send("$J=G91 X100 A100 F600")
        client.wait(1)
    else:
        client.start(HOT_JOB)
        client.wait(5)
        if when != "job":
            client.byte("!")
        if when in ("paused", "reheating"):
            client.wait_for(State.PAUSED)
        if when == "reheating":
            client.byte("~")
            client.wait(1)
    client.byte(byte)
    stopped_at = client.controller.mechanics.position
    assert client.controller.heater_power == 0
    client.wait(5)
    assert client.controller.mechanics.position == stopped_at
    assert status(client).startswith("<Alarm:11|" if byte == 0x18 else "<Alarm:10|")
    if byte == 0x9F:
        assert client.send("$H") == "error:50"
        client.byte(0x18)
    client.home()
    assert client.state is State.IDLE


def test_emergency_stop_button_blocks_reset_until_released() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(3)
    client.controller.press_emergency_stop(True)
    assert client.controller.heater_power == 0
    client.byte(0x18)
    assert status(client).startswith("<Alarm:10|")
    client.controller.press_emergency_stop(False)
    assert status(client).startswith("<Alarm:10|")
    client.byte(0x18)
    assert status(client).startswith("<Alarm:11|")


def test_broken_wire_is_detected_by_the_missing_current() -> None:
    client = homed()
    client.controller.mechanics.wire_broken = True
    client.wait(1)
    assert client.state is State.IDLE
    client.start(HOT_JOB)
    client.wait(0.1)
    assert client.controller.alarm == AlarmCode.WIRE_BROKEN
    assert client.controller.heater_power == 0


def test_overstretched_wire_breaks() -> None:
    client = homed()
    client.controller.mechanics.lose_steps(Axis.RIGHT_X, 100)
    client.controller.mechanics.lose_steps(Axis.RIGHT_Z, 90)
    assert client.send("$J=G91 A290 F1200") == "ok"
    client.wait_for(State.IDLE)
    assert client.controller.mechanics.wire_broken


# --- Jobs and protocol ---


@pytest.mark.parametrize(
    ("line", "error"),
    [
        ("G2 X10 I5", "error:20"),
        ("M8", "error:20"),
        ("G20", "error:20"),
        ("G1 X10 A10", "error:22"),
        ("G93 G1 X10 A10", "error:22"),
        ("G1 X10 X11 F5", "error:1"),
        ("G1 Xten", "error:1"),
        ("M3 S500", "error:39"),
        ("G1 X10 A10 F0", "error:39"),
        ("G4", "error:1"),
        ("G90 G91", "error:1"),
    ],
)
def test_bad_lines_are_refused_with_their_number(line: str, error: str) -> None:
    client = homed()
    assert client.upload(f"G21\n\n{line}\nM2") == error
    assert client.messages[-1].startswith("[MSG:Err: line 3: ")


def test_long_hot_dwell_is_only_allowed_before_the_first_cut() -> None:
    client = homed()
    assert client.upload("M3 S20\nG4 P30\nG94 G1 X20 A20 F600") == "ok"
    assert client.upload("M3 S20\nG94 G1 X20 A20 F600\nG4 P30") == "error:39"
    assert client.upload("M3 S20\nG94 G1 X20 A20 F600\nM5\nG4 P30") == "ok"


def test_offsets_and_relative_moves() -> None:
    client = homed()
    client.start("G92 X0 A0\nG0 X10 A10\nG91\nG0 X5 A5\nG90 G92.1\nG0 Z20 Y20\n(done) M30\nG2")
    client.wait_for(State.IDLE)
    assert client.controller.position == AxisPosition.square(20, 20)


def test_status_report_format() -> None:
    client = homed()
    client.start(HOT_JOB)
    client.wait(10)
    assert re.fullmatch(
        r"<Run\|MPos:\d+\.\d{3},3\.000,3\.000,\d+\.\d{3}\|FS:300\.0,30\|H:1,15"
        r"\|HC:30\.0,26\.10,1\.150,0\|Ov:100,100,100\|HCJ:4,6,job\.nc>",
        status(client),
    )


def test_other_lines() -> None:
    client = Client()
    assert client.send("") == "ok"
    assert client.send("$I") == "ok"
    assert "[HEATCUT:3]" in client.messages
    assert client.send("$FOO") == "error:3"
    assert client.send("G1 X10") == "error:9"
    assert client.send("$HCU=bad name,3,00000000") == "error:1"
    assert client.send("$J=" + "X" * 300) == "error:1"
    assert client.send("ä") == "error:1"
    assert client.send("$I\r") == "ok"


def test_upload_timeout_reset_and_alarm() -> None:
    client = homed()
    assert client.send("$HCU=a,3,c3a105a5") == "ok"
    client.wait(6)
    assert client.messages[-1] == "error:61"
    assert client.send("$HCU=a,3,c3a105a5") == "ok"
    client.controller.press_emergency_stop(True)
    client.controller.take_output()
    assert [client.send("G21") for _ in range(3)] == ["ok", "ok", "ok"]
    client.controller.press_emergency_stop(False)
    client.byte(0x18)
    assert client.send("$HCU=a,3,c3a105a5") == "ok"
    client.byte(0x18)
    assert client.send("$I") == "ok"


def test_damaged_upload_is_refused() -> None:
    client = homed()
    assert client.send("$HCU=a,3,c3a105a5") == "ok"
    assert [client.send(line) for line in ("G21", "G2", "G21")] == ["ok", "ok", "error:61"]
    assert client.send("$F=a") == "error:84"


def test_control_bytes_split_across_packets() -> None:
    controller = Controller()
    controller.receive(b"$")
    controller.receive(b"I?")
    assert controller.take_output()[0].startswith("<Alarm:11|")
    controller.receive(b"\r\n")
    assert controller.take_output()[-1] == "ok"


# --- Overrides ---


def test_speed_and_power_can_be_changed_while_cutting() -> None:
    client = homed()
    client.byte(0x91)
    client.start("G21 G90 G94\nM3 S30\nG1 X100 A100 F300\nG1 X300 A300\nG0 X500 A500\nM5")
    client.wait(4)
    path_speed = client.controller.speed
    for _ in range(3):
        client.byte(0x92)
        client.byte(0x9A)
    client.wait(2)
    assert client.controller.speed == pytest.approx(0.7 * path_speed)
    assert client.controller.heater_power == pytest.approx(39)
    assert "|Ov:70,100,130|" in status(client)
    for _ in range(9):
        client.byte(0x91)
        client.byte(0x9A)
    client.wait(2)
    assert client.controller.speed == pytest.approx(1.5 * path_speed)
    assert client.controller.heater_power == pytest.approx(45)
    client.byte("!")
    client.wait_for(State.PAUSED)
    client.byte(0x90)
    client.byte("~")
    client.wait(6)
    assert client.controller.speed == pytest.approx(path_speed)
    client.wait_for(State.IDLE)
    assert client.controller.position.left_x == pytest.approx(500)
    steps = [abs(b.left_x - a.left_x) for a, b in zip(client.path, client.path[1:], strict=False)]
    assert max(steps) <= 30 * 0.05 + 1e-6


def test_slowing_down_in_a_circle_stays_on_the_path() -> None:
    def cut(change: bool) -> list[AxisPosition]:
        client = homed()
        points = [
            f"X{200 + 40 * math.cos(i / 50 * math.tau):.4f} "
            f"A{200 + 40 * math.cos(i / 50 * math.tau):.4f} "
            f"Z{100 + 40 * math.sin(i / 50 * math.tau):.4f} "
            f"Y{100 + 40 * math.sin(i / 50 * math.tau):.4f}"
            for i in range(51)
        ]
        client.start(
            "\n".join(["G21 G90 G94", f"G0 {points[0]}", "F600", *map("G1 ".__add__, points)])
        )
        while client.state is State.RUNNING:
            client.wait(0.7)
            if change:
                client.byte(0x92 if int(client.controller.time) % 10 < 6 else 0x91)
        return client.path

    for position in cut(change=True)[600:]:
        radius = math.hypot(position.left_x - 200, position.left_z - 100)
        assert 39.8 < radius < 40.01


def test_overrides_need_a_job_and_start_again_with_the_next_one() -> None:
    client = homed()
    client.byte(0x92)
    assert client.controller.speed_override == 100
    client.start(HOT_JOB)
    client.byte(0x92)
    assert client.controller.speed_override == 90
    client.wait_for(State.IDLE)
    client.start("G21 G90 G94\nG1 X100 A100 F300")
    assert client.controller.speed_override == 100
