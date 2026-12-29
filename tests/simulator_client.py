"""Drives a simulated controller the way a client would, in virtual time."""

from __future__ import annotations

import zlib

from heatcut.axes import Axis, AxisPosition
from heatcut.simulator.controller import Controller, State
from heatcut.simulator.settings import SimulatorSettings


class Client:
    def __init__(self, seed: int = 1, switch_noise: float = 0.02) -> None:
        self.controller = Controller(
            settings=SimulatorSettings(seed=seed, switch_noise=switch_noise)
        )
        self.controller.client_connected()
        self.controller.take_output()
        self.messages: list[str] = []
        self.path: list[AxisPosition] = []
        self.true_path: list[AxisPosition] = []
        self.speeds: list[float] = []

    @property
    def state(self) -> State:
        return self.controller.state

    def send(self, line: str) -> str:
        """Send a line and return the answer, either `ok` or `error:<code>`."""
        self.controller.receive(line.encode() + b"\n")
        output = self.controller.take_output()
        self.messages += output[:-1]
        return output[-1] if output else ""

    def byte(self, value: int | str) -> list[str]:
        self.controller.receive(bytes([ord(value) if isinstance(value, str) else value]))
        output = self.controller.take_output()
        self.messages += output
        return output

    def wait(self, duration: float, step: float = 0.05, heartbeat: bool = True) -> None:
        elapsed = 0.0
        while elapsed < duration - 1e-9:
            if heartbeat:
                self.controller.receive(b"\xc0")
            self.controller.advance(step)
            elapsed += step
            self.path.append(self.controller.position)
            self.true_path.append(self.controller.mechanics.position)
            self.speeds.append(self.controller.speed)
        self.messages += self.controller.take_output()

    def wait_for(self, *states: State, limit: float = 3600, step: float = 0.05) -> float:
        start = self.controller.time
        while self.state not in states:
            assert self.controller.time - start < limit, f"still {self.state}"
            self.wait(step, step)
        return self.controller.time - start

    def home(self) -> None:
        assert self.send("$H") == "ok"
        self.wait_for(State.IDLE, State.ALARM, limit=600)

    def upload(self, gcode: str, name: str = "job.nc") -> str:
        lines = gcode.rstrip("\n").split("\n")
        check = zlib.crc32("".join(f"{line}\n" for line in lines).encode())
        assert self.send(f"$HCU={name},{len(lines)},{check:08x}") == "ok"
        answer = ""
        for line in lines:
            answer = self.send(line)
        return answer

    def start(self, gcode: str) -> None:
        assert self.upload(gcode) == "ok", self.messages
        self.controller.receive(b"\xc0")
        assert self.send("$F=job.nc") == "ok", self.messages


def homed(seed: int = 1, switch_noise: float = 0.0) -> Client:
    client = Client(seed, switch_noise)
    client.home()
    assert client.state is State.IDLE, client.messages
    client.path, client.true_path, client.speeds = [client.controller.position], [], [0.0]
    return client


def largest_difference(a: AxisPosition, b: AxisPosition) -> float:
    return max(abs(a[axis] - b[axis]) for axis in Axis)
