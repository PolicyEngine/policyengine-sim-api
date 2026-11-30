"""Refused ``POST /household-calculations`` bodies, located as before.

The route takes a body naming a stored household (``household_id``) or one
giving it (``household``), told apart by which of the two it has. Pydantic
puts the matched body's tag into every refused field's location
(``["body", "inline", "year"]``) and refuses a body with both or neither at
the body itself. API v1 passes the locations to its callers, so the route
answers them as it did when it took only stored households: without the tag;
a body that is not an object as before; a body with neither as one missing
``household_id``; and a body with both as one naming its household twice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from policyengine_simulation_entry.household_api_models import (
    HOUSEHOLD_SOURCE_ERROR,
    INLINE_HOUSEHOLD_TAG,
    STORED_HOUSEHOLD_TAG,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Sequence

    from fastapi import Request, Response

_BODY_TAGS: Final = frozenset({STORED_HOUSEHOLD_TAG, INLINE_HOUSEHOLD_TAG})
# The refusal of a body that is not a JSON object, as Pydantic words it for a
# model.
NOT_AN_OBJECT: Final = "model_attributes_type"
NOT_AN_OBJECT_MESSAGE: Final = (
    "Input should be a valid dictionary or object to extract fields from"
)
# The refusal of a body naming its household both ways.
HOUSEHOLD_GIVEN_TWICE: Final = "household_given_twice"
HOUSEHOLD_GIVEN_TWICE_MESSAGE: Final = (
    "Name a stored household with household_id or give one in household, not both"
)


def household_request_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    """Return the refusals of a household body with the body's tag left out.

    A field's location loses the tag Pydantic matched. A body that is not an
    object, and one with neither ``household_id`` nor ``household``, are
    refused as before: at the body, and as missing ``household_id``. One with
    both is refused as naming its household twice.
    """
    return [_located(dict(error)) for error in errors]


def _located(error: dict[str, Any]) -> dict[str, Any]:
    location = tuple(error.get("loc", ()))
    if location == ("body",) and error.get("type") == HOUSEHOLD_SOURCE_ERROR:
        body = error.get("input")
        if not isinstance(body, dict):
            return {
                "type": NOT_AN_OBJECT,
                "loc": ("body",),
                "msg": NOT_AN_OBJECT_MESSAGE,
                "input": body,
            }
        if "household_id" in body and "household" in body:
            return {
                "type": HOUSEHOLD_GIVEN_TWICE,
                "loc": ("body",),
                "msg": HOUSEHOLD_GIVEN_TWICE_MESSAGE,
                "input": body,
            }
        return {
            "type": "missing",
            "loc": ("body", "household_id"),
            "msg": "Field required",
            "input": body,
        }
    if len(location) >= 2 and location[0] == "body" and location[1] in _BODY_TAGS:  # noqa: PLR2004  # the body, then the tag
        return {**error, "loc": (location[0], *location[2:])}
    return error


class HouseholdCalculationRoute(APIRoute):
    """The household routes, whose refused bodies are located as before."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Return the route's handler, relocating a refused body's errors."""
        handle = super().get_route_handler()

        async def handle_household(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                raise RequestValidationError(
                    household_request_errors(error.errors()), body=error.body
                ) from None

        return handle_household
