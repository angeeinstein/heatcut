"""Error and alarm codes of the control connection. See docs/PROTOCOL.md."""

from __future__ import annotations

from enum import IntEnum


class ErrorCode(IntEnum):
    MALFORMED = 1
    BAD_NUMBER = 2
    UNKNOWN_COMMAND = 3
    WRONG_STATE = 8
    DIRECT_GCODE = 9
    OUT_OF_LIMITS = 15
    UNSUPPORTED_GCODE = 20
    FEED_MISSING = 22
    OUT_OF_RANGE = 39
    HOMING_REQUIRED = 46
    EMERGENCY_STOP = 50
    UPLOAD_FAILED = 61
    NO_SUCH_JOB = 84


class AlarmCode(IntEnum):
    RESET_WHILE_MOVING = 3
    SWITCH_NOT_RELEASED = 8
    SWITCH_NOT_FOUND = 9
    EMERGENCY_STOP = 10
    HOMING_REQUIRED = 11
    WIRE_BROKEN = 100


class CommandError(Exception):
    def __init__(self, code: ErrorCode, message: str, line: int | None = None) -> None:
        self.code = code
        self.line = line
        self.message = message if line is None else f"line {line}: {message}"
        super().__init__(self.message)
