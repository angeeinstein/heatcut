import math

import pytest
from simulator_client import Client, homed, largest_difference

from heatcut.axes import Axis, AxisPosition
from heatcut.config import load_machine_config
from heatcut.simulator.controller import State
from heatcut.simulator.examples import EXAMPLES, circle
from heatcut.simulator.gcode import Move, read_program
from heatcut.simulator.motion import Run

CONFIG = load_machine_config()
ACCELERATION = CONFIG.horizontal.acceleration.value


def moves(gcode: str) -> list[Move]:
    items = read_program(CONFIG, gcode, AxisPosition.square(100, 100))
    return [item for item in items if isinstance(item, Move)]


def test_trapezoid_timing_matches_the_analytical_result() -> None:
    phases = Run(CONFIG, moves("G91 G94\nG1 X100 F600"), 0.01).plan()
    speed, distance = 10.0, 100.0
    assert sum(p.duration for p in phases) == pytest.approx(distance / speed + speed / ACCELERATION)


def test_short_move_never_reaches_full_speed() -> None:
    phases = Run(CONFIG, moves("G91 G94\nG1 X0.1 F1200"), 0.01).plan()
    assert len(phases) == 2
    assert sum(p.duration for p in phases) == pytest.approx(2 * math.sqrt(0.1 / ACCELERATION))


def test_all_axes_finish_together_on_target() -> None:
    client = homed()
    client.start("G90 G94\nG1 X50 A20 Z30 Y10 F600")
    client.wait_for(State.IDLE)
    assert client.controller.position == AxisPosition(left_x=50, left_z=30, right_x=20, right_z=10)
    start, end = client.path[0], client.controller.position
    for point in client.path:
        shares = [(point[a] - start[a]) / (end[a] - start[a]) for a in Axis if end[a] != start[a]]
        assert max(shares) - min(shares) < 1e-6


def test_rapid_respects_every_axis() -> None:
    client = homed()
    client.start("G0 X200 A200 Z100 Y100")
    client.wait_for(State.IDLE, step=0.05)
    for a, b in zip(client.path, client.path[1:], strict=False):
        for axis in Axis:
            limit = CONFIG.axis(axis).max_speed.value * 0.05
            assert abs(b[axis] - a[axis]) <= limit + 1e-6


def test_inverse_time_feed_sets_the_duration() -> None:
    [move] = moves("G91 G93\nG1 X30 A10 F2")
    assert move.speed is not None
    assert math.hypot(30, 10) / move.speed == pytest.approx(30)


def test_circle_holds_its_feed() -> None:
    client = homed()
    client.start(circle())
    client.wait_for(State.IDLE)
    cutting = [
        speed
        for speed, point in zip(client.speeds, client.path, strict=True)
        if 351 < point.left_x < 449 and point.left_z < 171
    ]
    assert len(cutting) > 1000
    assert min(cutting) == pytest.approx(max(cutting), rel=0.01)


def test_corner_is_slowed_down_but_not_stopped() -> None:
    run = Run(CONFIG, moves("G91 G94\nG1 X10 A10 F1200\nG1 Z10 Y10 F1200"), 0.01)
    corner = next(p for p in run.plan() if p.move == 1)
    assert 0 < corner.speed < 5


def test_hold_and_resume_give_the_same_path() -> None:
    plain, held = homed(), homed()
    for client in (plain, held):
        client.path = []
        client.start(circle(segments=60))
    plain.wait_for(State.IDLE)
    pauses = 0
    while held.state is not State.IDLE:
        held.wait(17, step=0.05)
        if held.state is State.RUNNING:
            held.byte("!")
            held.wait_for(State.PAUSED)
            held.byte("~")
            pauses += 1
    assert pauses > 5
    center, radius = (400, 120), 50
    for client in (plain, held):
        on_circle = [p for p in client.path if p.left_x > 350.5 and p.left_z < 175]
        errors = [
            abs(math.hypot(p.left_x - center[0], p.left_z - center[1]) - radius) for p in on_circle
        ]
        # The largest error is that of a 60-sided polygon.
        assert max(errors) <= radius * (1 - math.cos(math.pi / 60)) + 1e-3
    assert held.controller.position == plain.controller.position


def test_time_step_does_not_change_the_result() -> None:
    durations = []
    for step in (0.007, 0.05, 0.5):
        client = homed()
        client.start(circle(segments=60))
        begin = client.controller.time
        client.wait_for(State.IDLE, step=step)
        durations.append(client.controller.time - begin)
    assert max(durations) - min(durations) <= 0.55


@pytest.mark.parametrize("name", list(EXAMPLES))
def test_examples_run_to_the_end(name: str) -> None:
    client = homed()
    client.start(EXAMPLES[name]())
    client.wait_for(State.IDLE)
    assert "[MSG:Job finished: job.nc]" in client.messages
    assert client.controller.heater_power == 0
    assert not client.controller.mechanics.wire_broken


def test_same_seed_gives_the_same_result() -> None:
    def run(seed: int) -> list[AxisPosition]:
        client = Client(seed, switch_noise=0.02)
        client.home()
        client.start(circle(segments=30))
        client.wait_for(State.IDLE)
        return client.true_path

    assert run(3) == run(3)
    assert largest_difference(run(3)[-1], run(4)[-1]) > 0
