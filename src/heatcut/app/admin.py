"""One admin PIN in front of the settings, so that nobody changes them by accident.

It says "think before you change this" and guards no secret: it is stored as it is, where
`./heatcut info` can show it, and wrong attempts are not limited.

To protect a route, add `dependencies=[ADMIN]` to it. The interface needs nothing more: it asks
for the PIN when the answer is `AdminRequired`, and then sends the request again.
"""

from __future__ import annotations

import math
import secrets
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict

from heatcut.app.settings import STANDARD_PIN, Pin, SettingsStore

UNLOCK_S = 600.0
COOKIE = "heatcut_admin"
HEADER = "X-Admin-Seconds"
"""In every answer: how much longer this browser may change settings."""


class AdminRequired(Exception):
    """The PIN must be entered first."""


class WrongPin(Exception):
    pass


class PinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pin: Pin


class Admin:
    """Who has entered the PIN. Everybody is locked out again when HeatCut restarts."""

    def __init__(self, settings: SettingsStore) -> None:
        self._settings = settings
        self._until: dict[str, float] = {}

    @property
    def standard_pin(self) -> bool:
        """Nobody has chosen another PIN yet."""
        return self._settings.current.admin_pin == STANDARD_PIN

    def unlock(self, pin: str) -> str:
        """Returns the token for the browser's cookie."""
        if pin != self._settings.current.admin_pin:
            raise WrongPin
        now = time.monotonic()
        self._until = {token: until for token, until in self._until.items() if until > now}
        token = secrets.token_urlsafe(24)
        self._until[token] = now + UNLOCK_S
        return token

    def lock(self, token: str | None) -> None:
        self._until.pop(token or "", None)

    def remaining(self, token: str | None) -> float:
        return max(0.0, self._until.get(token or "", 0.0) - time.monotonic())

    def require(self, token: str | None) -> None:
        """Every change starts the time again, so it does not run out during the work."""
        if token is None or not self.remaining(token):
            raise AdminRequired
        self._until[token] = time.monotonic() + UNLOCK_S

    def set_pin(self, pin: str) -> None:
        self._settings.save(self._settings.current.model_copy(update={"admin_pin": pin}))


def _admin(request: Request) -> Admin:
    admin: Admin = request.app.state.admin
    return admin


def _require(request: Request) -> None:
    _admin(request).require(request.cookies.get(COOKIE))


ADMIN = Depends(_require)
_Admin = Annotated[Admin, Depends(_admin)]

router = APIRouter(prefix="/api/admin")


@router.get("")
async def about(admin: _Admin) -> dict[str, Any]:
    """The interface shows the PIN as long as it is the one that HeatCut came with."""
    return {"standard_pin": STANDARD_PIN if admin.standard_pin else None}


@router.post("/unlock")
async def unlock(body: PinRequest, request: Request, admin: _Admin) -> Response:
    token = admin.unlock(body.pin)
    request.state.admin_token = token
    response = Response(status_code=204)
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict")
    return response


@router.post("/lock")
async def lock(request: Request, admin: _Admin) -> Response:
    admin.lock(request.cookies.get(COOKIE))
    return Response(status_code=204)


@router.put("/pin", dependencies=[ADMIN])
async def set_pin(body: PinRequest, admin: _Admin) -> Response:
    admin.set_pin(body.pin)
    return Response(status_code=204)


def add_remaining(request: Request, response: Response) -> None:
    token = getattr(request.state, "admin_token", request.cookies.get(COOKIE))
    response.headers[HEADER] = str(math.floor(_admin(request).remaining(token)))
