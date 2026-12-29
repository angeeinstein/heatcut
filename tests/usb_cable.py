"""A pretended USB cable: a pseudo terminal in front of a controller that listens on TCP.

The controller stays switched on while the cable is unplugged, like a board with its own supply.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import pty

from heatcut.backend.link import UsbDevice

ID = "/dev/serial/by-id/usb-Test_Board-if00"


class UsbCable:
    def __init__(self) -> None:
        self.devices: list[UsbDevice] = []
        """What the computer sees, in place of `usb_devices`."""
        self.from_board = bytearray()
        self._master: int | None = None
        self._slave = -1
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task[None] | None = None

    async def attach(self, port: int) -> None:
        """Switch the board on. The cable is not plugged in yet."""
        reader, self._writer = await asyncio.open_connection("127.0.0.1", port)
        self._task = asyncio.create_task(self._board_to_computer(reader))

    def plug_in(self) -> None:
        self._master, self._slave = pty.openpty()
        os.set_blocking(self._master, False)
        asyncio.get_running_loop().add_reader(self._master, self._computer_to_board)
        self.devices = [UsbDevice(id=ID, path=os.ttyname(self._slave), name="Test board")]

    def unplug(self) -> None:
        self.devices = []
        if self._master is not None:
            asyncio.get_running_loop().remove_reader(self._master)
            os.close(self._master)
            os.close(self._slave)
            self._master = None

    async def close(self) -> None:
        self.unplug()
        if self._task:
            self._task.cancel()
        if self._writer:
            self._writer.close()

    def type(self, data: bytes) -> None:
        """Reach the board directly, for what another program left behind."""
        assert self._writer
        self._writer.write(data)

    def _computer_to_board(self) -> None:
        assert self._master is not None and self._writer
        with contextlib.suppress(BlockingIOError):
            self._writer.write(os.read(self._master, 4096))

    async def _board_to_computer(self, reader: asyncio.StreamReader) -> None:
        while data := await reader.read(4096):
            self.from_board += data
            if self._master is not None:
                with contextlib.suppress(BlockingIOError):
                    os.write(self._master, data)
