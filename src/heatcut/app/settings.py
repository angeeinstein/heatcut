"""Settings the user changes in the interface, stored in the data folder."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

log = logging.getLogger(__name__)

Pin = Annotated[str, Field(pattern=r"^[0-9]{4}$")]
STANDARD_PIN = "1234"


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: Literal["simulator", "machine"] = "simulator"
    via: Literal["usb", "network"] = "usb"
    """How the real controller is connected. Not used for the simulator, like all below."""
    device: Annotated[str, Field(max_length=500)] = ""
    """`UsbDevice.id` of the controller. Empty: the only one there is."""
    host: Annotated[str, Field(pattern=r"^[A-Za-z0-9.:-]{0,253}$")] = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 23

    @model_validator(mode="before")
    @classmethod
    def _from_before_usb(cls, values: Any) -> Any:
        """Settings saved before there was USB have an address and nothing else."""
        if isinstance(values, dict) and "via" not in values and values.get("host"):
            return {**values, "via": "network"}
        return values


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    connection: Connection = Connection()
    admin_pin: Pin = STANDARD_PIN


class SettingsStore:
    def __init__(self, folder: Path) -> None:
        self._path = folder / "settings.json"
        self.current = self._load()

    def _load(self) -> Settings:
        try:
            return Settings.model_validate_json(self._path.read_bytes())
        except FileNotFoundError:
            return Settings()
        except (OSError, ValidationError) as error:
            log.warning("cannot read %s, using defaults: %s", self._path, error)
            return Settings()

    def save(self, settings: Settings) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(settings.model_dump_json(indent=2))
        os.replace(temporary, self._path)
        self.current = settings
