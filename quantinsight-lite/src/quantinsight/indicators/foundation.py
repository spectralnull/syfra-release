"""Parameter contract used by the MSS indicator and its AlgoMaker adapter."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
import math
import re


IndicatorParameterValue = str | int | float | bool


class IndicatorParameterType(str, Enum):
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SELECT = "select"
    COLOR = "color"


class IndicatorError(RuntimeError):
    """Base error for the public indicator foundation."""


class InvalidIndicatorParametersError(IndicatorError, ValueError):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class IndicatorParameterDefinition:
    key: str
    label: str
    type: IndicatorParameterType
    default_value: IndicatorParameterValue | None = None
    required: bool = False
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    options: tuple[IndicatorParameterValue, ...] = ()
    group: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        key = self.key.strip()
        label = self.label.strip()
        if not key or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise ValueError("indicator parameter key must be snake_case")
        if not label:
            raise ValueError("indicator parameter label cannot be empty")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("indicator parameter minimum cannot exceed maximum")
        if self.step is not None and self.step <= 0:
            raise ValueError("indicator parameter step must be positive")
        if self.type is IndicatorParameterType.SELECT and not self.options:
            raise ValueError("select indicator parameters require options")
        if self.type is not IndicatorParameterType.SELECT and self.options:
            raise ValueError("options are only valid for select indicator parameters")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "options", tuple(self.options))
        if self.default_value is not None:
            self.validate(self.default_value)

    def validate(self, value: IndicatorParameterValue) -> IndicatorParameterValue:
        if self.type is IndicatorParameterType.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                raise InvalidIndicatorParametersError(f"{self.key} must be an integer")
        elif self.type is IndicatorParameterType.NUMBER:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise InvalidIndicatorParametersError(f"{self.key} must be a number")
        elif self.type is IndicatorParameterType.BOOLEAN:
            if not isinstance(value, bool):
                raise InvalidIndicatorParametersError(f"{self.key} must be a boolean")
        elif self.type is IndicatorParameterType.COLOR:
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise InvalidIndicatorParametersError(f"{self.key} must be a #RRGGBB color")
        elif value not in self.options:
            raise InvalidIndicatorParametersError(
                f"{self.key} must be one of {list(self.options)!r}"
            )
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(float(value)):
                raise InvalidIndicatorParametersError(f"{self.key} must be finite")
            if self.minimum is not None and value < self.minimum:
                raise InvalidIndicatorParametersError(
                    f"{self.key} must be greater than or equal to {self.minimum}"
                )
            if self.maximum is not None and value > self.maximum:
                raise InvalidIndicatorParametersError(
                    f"{self.key} must be less than or equal to {self.maximum}"
                )
        return value
