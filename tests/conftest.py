from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

import pytest
from fake_controller import FakeController

from heatcut.config import MachineConfig, load_machine_config


@pytest.fixture
def machine() -> MachineConfig:
    return load_machine_config()


@pytest.fixture
async def fake() -> AsyncIterator[FakeController]:
    controller = FakeController()
    await controller.start()
    yield controller
    await controller.stop()


async def eventually(condition: Callable[[], object], timeout: float = 3) -> None:
    """Wait until the condition holds, or fail."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)
