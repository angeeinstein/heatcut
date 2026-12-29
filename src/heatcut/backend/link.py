"""Ways to reach a controller: over the network or through a USB cable."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import termios
from asyncio import StreamReader, StreamWriter
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import serial
from serial.tools import list_ports
from serial_asyncio_fast import SerialTransport

from heatcut.backend.base import ConnectionLost

BAUD_RATE = 115200
"""Only matters for boards with a separate USB chip. The others always use the full USB speed."""
_BY_ID = Path("/dev/serial/by-id")


class Link(Protocol):
    @property
    def name(self) -> str:
        """For messages to the user."""

    @property
    def always_greets(self) -> bool:
        """True if the controller starts every connection with its greeting and a clean line."""

    async def open(self) -> tuple[StreamReader, StreamWriter]:
        """Raises `ConnectionLost` or `OSError`."""

    async def close(self, writer: StreamWriter) -> None: ...


@dataclass(frozen=True, slots=True)
class NetworkLink:
    host: str
    port: int

    @property
    def name(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def always_greets(self) -> bool:
        return True

    async def open(self) -> tuple[StreamReader, StreamWriter]:
        return await asyncio.open_connection(self.host, self.port)

    async def close(self, writer: StreamWriter) -> None:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()


@dataclass(frozen=True, slots=True)
class UsbDevice:
    id: str
    """Stays the same when the cable is plugged in again, if the system knows such a name."""
    path: str
    name: str


def usb_devices() -> list[UsbDevice]:
    """Everything on this computer's USB ports that could be a controller."""
    lasting = {}
    with contextlib.suppress(OSError):
        lasting = {str(link.resolve()): str(link) for link in sorted(_BY_ID.iterdir())}
    return [
        UsbDevice(
            id=lasting.get(port.device, port.device),
            path=port.device,
            name=" ".join(filter(None, (port.manufacturer, port.product))) or "USB device",
        )
        for port in sorted(list_ports.comports())
        if port.vid is not None
    ]


@dataclass(frozen=True, slots=True)
class UsbLink:
    device: str = ""
    """`UsbDevice.id`. Empty: the only one there is."""

    @property
    def name(self) -> str:
        return "the USB port"

    @property
    def always_greets(self) -> bool:
        return False

    def _find(self) -> str:
        devices = usb_devices()
        if self.device:
            for device in devices:
                if self.device in (device.id, device.path):
                    return device.path
            raise ConnectionLost("The controller is not plugged in, or it is switched off.")
        if not devices:
            raise ConnectionLost("No controller is plugged into a USB port of this computer.")
        if len(devices) > 1:
            raise ConnectionLost(
                "Several USB devices could be the controller. Choose one in the settings."
            )
        return devices[0].path

    async def open(self) -> tuple[StreamReader, StreamWriter]:
        # In a thread, because a board that hangs can hold this up for seconds.
        opening = asyncio.ensure_future(asyncio.to_thread(self._open))
        try:
            port = await asyncio.shield(opening)
        except asyncio.CancelledError:
            opening.add_done_callback(_close_unused)
            raise
        loop = asyncio.get_running_loop()
        reader = StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        transport = SerialTransport(loop, protocol, port)
        return reader, StreamWriter(transport, protocol, reader, loop)

    def _open(self) -> serial.Serial:
        path = self._find()
        try:
            return serial.Serial(path, BAUD_RATE, exclusive=True)
        except serial.SerialException as error:
            if error.errno in (errno.EACCES, errno.EPERM):
                raise ConnectionLost(
                    "HeatCut may not use the USB port. Run ./heatcut apply on its computer."
                ) from error
            if error.errno in (errno.EBUSY, errno.EAGAIN):
                raise ConnectionLost("Another program is using the controller.") from error
            raise

    async def close(self, writer: StreamWriter) -> None:
        transport = writer.transport
        assert isinstance(transport, SerialTransport)
        if not transport.is_closing():
            if transport.serial:
                # Otherwise closing waits until a board that hangs has taken the rest.
                with contextlib.suppress(OSError, termios.error):
                    transport.serial.reset_output_buffer()
            transport.abort()
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(1):
                await writer.wait_closed()


def _close_unused(opening: asyncio.Future[serial.Serial]) -> None:
    if not opening.cancelled() and opening.exception() is None:
        opening.result().close()
