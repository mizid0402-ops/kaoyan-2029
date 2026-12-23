"""M43 immutable course identities and event replay; timetable_changes.md.

Public values: CourseSlot, CourseChanges. No dependency on M18 or HTTP.
"""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path


@dataclass(frozen=True)
class CourseSlot:
    semester: str
    origin_day: date
    course_index: int
    origin_period: int
    day: date
    period: int
    name: str

    @property
    def key(self):
        return (self.semester, self.origin_day.isoformat(), self.course_index, self.origin_period)


@dataclass(frozen=True)
class CourseChanges:
    basis: dict
    events: tuple = ()
    positions: dict = field(default_factory=dict)
    path: Path | None = None
    raw: bytes | None = None
    fingerprint: dict = field(default_factory=dict)

    @property
    def revision(self):
        return len(self.events)

    @property
    def active_moves(self):
        stack = []
        for event in self.events:
            if event["kind"] == "move":
                stack.append(event)
            else:
                stack.pop()
        return stack
