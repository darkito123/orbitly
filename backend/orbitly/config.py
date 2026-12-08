"""Joseph's own rotation, as confirmed on 9 Dec 2026.

7-week cycle: 1 night week followed by 6 normal weeks, Monday to Friday.
Normal shift 08:00-16:30. Night shift starts 22:30 and ends 07:00 the next morning.
The night week of 7-11 December 2026 is the anchor.

Later this moves into the database so every user can set their own rotation.
"""

from datetime import date, time

from .rotation import Rotation, ShiftTemplate

DEFAULT_ROTATION = Rotation(
    anchor_monday=date(2026, 12, 7),
    week_pattern=("night", "normal", "normal", "normal", "normal", "normal", "normal"),
    templates={
        "normal": ShiftTemplate("normal", time(8, 0), time(16, 30)),
        "night": ShiftTemplate("night", time(22, 30), time(7, 0)),
    },
    workdays=(0, 1, 2, 3, 4),
    timezone="Europe/Amsterdam",
)
