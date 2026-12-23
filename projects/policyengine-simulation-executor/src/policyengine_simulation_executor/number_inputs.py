"""Check that a household's number inputs are numbers.

A number variable takes a JSON number, a boolean or null. It also takes text
that is exactly one written number of at most 100 characters, such as
``"1200"`` or ``"-1.5e3"``. Any other text is an input error. Enum, string,
date and boolean variables keep the text they are given.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from policyengine_core.errors import SituationParsingError

if TYPE_CHECKING:
    from policyengine_core.taxbenefitsystems import TaxBenefitSystem

Path = tuple[str, ...]

_AXES_KEY = "axes"
# The axis fields that hold text: a variable's name and a period.
_AXIS_TEXT_FIELDS = frozenset({"name", "period"})
_LONGEST_NUMBER_TEXT = 100
_INTEGER_TEXT = re.compile(r"[+-]?[0-9]+")
_NUMBER_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_WRITTEN_INFINITIES = {"Infinity": math.inf, "-Infinity": -math.inf}
# The variable types, by name, whose values may be text.
_TEXT_VALUE_TYPES = frozenset({"Enum", "str", "date", "bool"})


class NumberInputError(SituationParsingError):
    """A household value is text where it can't be.

    policyengine-core's error reads a key that is all digits, such as a year,
    as a list position. This one names where the value is as it was given.
    """

    def __init__(self, path: Path, message: str) -> None:
        """Say what is wrong with the value at ``path``."""
        self.error = {".".join(path): message}
        self.code = None
        Exception.__init__(self, str(self.error))


def parse_number_text(text: str) -> int | float | None:
    """Return the number ``text`` writes, or None when it isn't just one."""
    if text in _WRITTEN_INFINITIES:
        return _WRITTEN_INFINITIES[text]
    if len(text) > _LONGEST_NUMBER_TEXT:
        return None
    written = text.strip(" ")
    if _INTEGER_TEXT.fullmatch(written):
        return int(written)
    if not _NUMBER_TEXT.fullmatch(written):
        return None
    number = float(written)
    return number if math.isfinite(number) else None


def read_number_inputs(
    situation: dict[str, Any], system: TaxBenefitSystem
) -> dict[str, Any]:
    """Return a copy of ``situation`` with every number input as a number.

    The keys are read as policyengine-core reads them: ``axes``, an entity's
    plural holding named records, an entity's singular holding one record, or
    else a variable. Text is refused under every name not known to take it, one
    the model lacks included, with a ``NumberInputError`` that says where it
    is. So is text in an axis, other than its variable's name and its period.
    """
    roles = {
        entity.key: frozenset(
            role.plural or role.key for role in getattr(entity, "roles", ())
        )
        for entity in system.entities
    }
    roles_by_plural = {entity.plural: roles[entity.key] for entity in system.entities}

    result: dict[str, Any] = {}
    for key, value in situation.items():
        if key == _AXES_KEY:
            result[key] = _read_axes(value, (key,))
        elif key in roles_by_plural and isinstance(value, dict):
            result[key] = {
                entity_id: _read_record(
                    record, roles_by_plural[key], system, (key, entity_id)
                )
                for entity_id, record in value.items()
            }
        elif key in roles:
            result[key] = _read_record(value, roles[key], system, (key,))
        else:
            result[key] = _read_variable(key, value, system, (key,))
    return result


def _read_axes(value: object, path: Path) -> object:
    """Read every text in the axes but each axis's variable name and period."""
    if isinstance(value, list):
        return [
            _read_axes(item, (*path, str(index))) for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        return {
            field: item
            if field in _AXIS_TEXT_FIELDS and isinstance(item, str)
            else _read_numbers(item, (*path, str(field)))
            for field, item in value.items()
        }
    return _read_numbers(value, path)


def _read_record(
    record: object, roles: frozenset[str], system: TaxBenefitSystem, path: Path
) -> object:
    """Read one entity's variables, leaving its membership lists alone."""
    if not isinstance(record, dict):
        return _read_numbers(record, path)
    return {
        name: value
        if name in roles
        else _read_variable(name, value, system, (*path, name))
        for name, value in record.items()
    }


def _read_variable(
    name: str, value: object, system: TaxBenefitSystem, path: Path
) -> object:
    variable = system.variables.get(name)
    if variable is not None and variable.value_type.__name__ in _TEXT_VALUE_TYPES:
        return value
    return _read_numbers(value, path)


def _read_numbers(value: object, path: Path) -> object:
    """Read every text in a value, by period and in lists."""
    if isinstance(value, str):
        number = parse_number_text(value)
        if number is None:
            raise NumberInputError(path, "Expected a number, not text.")
        return number
    if isinstance(value, dict):
        return {
            key: _read_numbers(item, (*path, str(key))) for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _read_numbers(item, (*path, str(index))) for index, item in enumerate(value)
        ]
    return value
