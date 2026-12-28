import copy
import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from heatcut.axes import Axis
from heatcut.config import (
    MachineConfig,
    default_machine_path,
    iter_params,
    load_machine_config,
)

ROOT = Path(__file__).parents[1]


@pytest.fixture
def raw() -> dict[str, Any]:
    return tomllib.loads(default_machine_path().read_text(encoding="utf-8"))


def test_defaults_match_the_owners_cut_volume() -> None:
    config = load_machine_config()
    assert config.axis(Axis.LEFT_X).max_position.value == 2000
    assert config.axis(Axis.RIGHT_Z).max_position.value == 500
    assert config.wire.cutting_length.value == 1000


def test_custom_file_is_loaded(tmp_path: Path) -> None:
    text = default_machine_path().read_text(encoding="utf-8")
    custom = tmp_path / "machine.toml"
    custom.write_text(text.replace('"Hot-wire cutter"', '"Other"'), encoding="utf-8")
    assert load_machine_config(custom).name == "Other"


def test_open_values_and_open_questions_agree() -> None:
    """Core principle 6, in both directions."""
    documented = {
        line.split("`")[1]
        for line in (ROOT / "docs/OPEN_QUESTIONS.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| `")
    }
    open_values = {
        path for path, param in iter_params(load_machine_config()) if param.confidence.is_open
    }
    assert documented == open_values


@pytest.mark.parametrize(
    ("section", "key", "field", "value"),
    [
        ("wire", "span", "unit", "m"),
        ("wire", "span", "value", -1),
        ("wire", "span", "value", float("nan")),
        ("wire", "span", "confidence", "guess"),
        ("wire", "cutting_length", "value", 1200),
        ("horizontal", "max_position", "value", -10),
        ("horizontal", "home_position", "value", 2500),
        ("vertical", "homing_speed", "value", 100),
        ("vertical", "homing_latch_speed", "value", 10),
        ("vertical", "homing_backoff", "value", 600),
        ("heater", "max_power", "value", 500),
        ("heater", "link_timeout", "value", 0),
        ("heater", "reheat_time", "value", 60),
        ("heater", "pause_power_fraction", "value", 1.5),
    ],
)
def test_bad_values_are_rejected(
    raw: dict[str, Any], section: str, key: str, field: str, value: object
) -> None:
    MachineConfig.model_validate(copy.deepcopy(raw))
    raw[section][key][field] = value
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(raw)


def test_missing_and_unknown_keys_are_rejected(raw: dict[str, Any]) -> None:
    missing = copy.deepcopy(raw)
    del missing["wire"]["span"]
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(missing)
    raw["wire"]["spam"] = 1
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(raw)


def test_gcode_letters_must_be_complete_and_unique(raw: dict[str, Any]) -> None:
    duplicate = copy.deepcopy(raw)
    duplicate["gcode_letters"]["right_x"] = "X"
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(duplicate)
    del raw["gcode_letters"]["right_x"]
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(raw)
