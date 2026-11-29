"""Trigger settings for a buffered DSCope capture."""

import sys
from dataclasses import dataclass
from typing import Literal, Optional, Union


@dataclass(frozen=True)
class Trigger:
    """Select an edge trigger on one input or combine CH0 and CH1 with AND or OR.

    Specify either a raw ADC code or a signed voltage in mV at the probe tip.
    Combined triggers accept a common threshold or a pair in CH0, CH1 order.
    Omitting both channel and combine selects automatic capture.
    With neither threshold supplied, the default is ADC code 128.
    """

    channel: Optional[int] = None
    edge: str = "rising"
    level_adc: Optional[Union[int, tuple[int, int]]] = None
    level_mv: Optional[Union[float, tuple[float, float]]] = None
    pretrigger_percent: int = 50
    combine: Optional[Literal["and", "or"]] = None

    def __post_init__(self):
        if self.combine not in (None, "and", "or"):
            raise ValueError("combine must be 'and', 'or', or None")
        if self.combine is not None and self.channel is not None:
            raise ValueError("Specify either a channel or a combined trigger")
        if self.channel is not None and (type(self.channel) is not int or self.channel not in (0, 1)):
            raise ValueError("The trigger channel must be CH0, CH1, or None for auto")
        if self.edge not in ("rising", "falling"):
            raise ValueError("edge must be rising or falling")
        if type(self.pretrigger_percent) is not int or not 0 <= self.pretrigger_percent <= 90:
            raise ValueError("Pretrigger position must be an integer from 0 to 90 percent")
        if self.level_mv is not None:
            if self.level_adc is not None:
                raise ValueError("Specify either level_adc or level_mv")
            if not self.channels:
                raise ValueError("A millivolt threshold requires a trigger channel")
            if any(type(level) not in (int, float) or not -sys.float_info.max <= level <= sys.float_info.max
                   for level in self._levels(self.level_mv)):
                raise ValueError("level_mv must be a finite number")
        elif self.level_adc is None:
            object.__setattr__(self, "level_adc", 128)
        elif any(not isinstance(level, int) or not 0 <= level <= 255 for level in self._levels(self.level_adc)):
            raise ValueError("level_adc must be an integer from 0 to 255")

    @property
    def channels(self) -> tuple[int, ...]:
        """Return the input channels used by the trigger."""
        if self.combine is not None:
            return (0, 1)
        return () if self.channel is None else (self.channel,)

    def _levels(self, level):
        if isinstance(level, tuple):
            if self.combine is None or len(level) != 2:
                raise ValueError("A threshold pair requires a combined trigger and one value per channel")
            return level
        return (level,) * max(1, len(self.channels))
