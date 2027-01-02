"""A minimal controller for tests of the application. It speaks docs/PROTOCOL.md, but moves
instantly and checks nothing. Tests set its state directly."""

from __future__ import annotations

import asyncio
import contextlib

_OVERRIDES = {0x91: (0, 10), 0x92: (0, -10), 0x93: (0, 1), 0x94: (0, -1)}
_OVERRIDES |= {0x9A: (1, 10), 0x9B: (1, -10), 0x9C: (1, 1), 0x9D: (1, -1)}


class FakeController:
    def __init__(self) -> None:
        self.state = "Idle"
        self.position = [100.0, 100.0, 100.0, 100.0]  # X, Y, Z, A
        self.homed = 15
        self.power = 0.0
        self.pins = ""
        self.lines: list[str] = []
        """Every line received, without the uploaded ones."""
        self.realtime: list[int] = []
        """Every real-time byte except ? and heartbeats."""
        self.heartbeats = 0
        self.uploaded: list[str] = []
        self.answers: dict[str, str] = {}
        """Answer for lines that start with the key, instead of ok."""
        self.overrides: list[int] | None = None
        """Speed and power in percent, reported during a job if set."""
        self.silent = False
        self.ignored: set[int] = set()
        """Real-time bytes it does not react to."""
        self.hold_upload = asyncio.Event()
        self.hold_upload.set()
        self.port = 0
        self._server: asyncio.Server | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
        self.drop()

    def drop(self) -> None:
        if self._writer:
            self._writer.close()

    def _write(self, text: str) -> None:
        if self._writer and not self.silent:
            self._writer.write(f"{text}\r\n".encode())

    def _report(self) -> None:
        position = ",".join(f"{v:.3f}" for v in self.position)
        pins = f"|Pn:{self.pins}" if self.pins else ""
        if self.overrides and self.state == "Run":
            pins += f"|Ov:{self.overrides[0]},100,{self.overrides[1]}"
        job = "|HCJ:1,5,job" if self.state[:3] in ("Run", "Hol") else ""
        self._write(
            f"<{self.state}|MPos:{position}|FS:0,0{pins}"
            f"|H:{int(self.homed == 15)},{self.homed}|HC:{self.power:.1f},,,0{job}>"
        )

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._write("GrblHAL 1.1f ['$' or '$HELP' for help]")
        line = b""
        awaited = 0
        with contextlib.suppress(OSError):
            while data := await reader.read(1):
                byte = data[0]
                if data == b"?":
                    self._report()
                elif byte == 0xC0:
                    self.heartbeats += 1
                elif data in (b"!", b"~") or byte in (0x18, 0x19) or byte >= 0x80:
                    self._act(byte)
                elif data != b"\n":
                    line += data
                elif awaited:
                    self.uploaded.append(line.decode())
                    line = b""
                    awaited -= 1
                    if awaited:
                        self._write("ok")
                    else:
                        await self.hold_upload.wait()
                        self._write(self.answers.get("upload", "ok"))
                else:
                    awaited = self._run(line.decode())
                    line = b""

    def _act(self, byte: int) -> None:
        if self.overrides and byte in _OVERRIDES:
            index, change = _OVERRIDES[byte]
            self.overrides[index] += change
            return
        self.realtime.append(byte)
        if byte in self.ignored:
            return
        if byte == ord("!"):
            self.state = "Hold:0"
        elif byte == 0xC1:
            self.power = 0.0
            self.state = {"Run": "Hold:0", "Jog": "Idle" if self.homed else "Alarm:11"}.get(
                self.state, self.state
            )
        elif byte == ord("~"):
            self.state = "Run"
        elif byte == 0x9F:
            self.state, self.homed, self.power = "Alarm:10", 0, 0.0
        elif byte == 0x18:
            self.state, self.homed, self.power = "Alarm:11", 0, 0.0
            self._write("GrblHAL 1.1f ['$' or '$HELP' for help]")
        elif byte in (0x19, 0x85):
            self.state = "Idle" if self.homed else self.state.replace("Jog", "Alarm:11")
            if byte == 0x19:
                self.power = 0.0

    def _run(self, line: str) -> int:
        """Answer a line and return how many lines of a job follow."""
        self.lines.append(line)
        for start, answer in self.answers.items():
            if line.startswith(start):
                for part in answer.split("\n"):
                    self._write(part)
                return 0
        if line == "$I":
            self._write("[AXS:4:XYZA]")
            self._write("[HEATCUT:3]")
        elif line == "$H":
            self.state, self.homed = "Idle", 15
        elif line.startswith("$J"):
            self.state = "Jog"
        elif line.startswith("$F"):
            self.state = "Run"
        elif line.startswith("M3"):
            self.power = float(line.split("S")[1])
        elif line == "M5":
            self.power = 0.0
        self._write("ok")
        if line.startswith("$HCU="):
            self.uploaded = []
            return int(line.split(",")[1])
        return 0
