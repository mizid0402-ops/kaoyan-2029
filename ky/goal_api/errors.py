"""goal_api typed read errors (contracts/goal_api.md).

Public ports: GoalApiError, InvalidDay, DayNotFound, InvalidFrozenData, StoreReadFailed.
"""

from ky.models import ContractError


class GoalApiError(ContractError):
    """A contract failure with a stable API code, status and optional field."""

    def __init__(
        self, message: str, field: str | None = None, *, code: str, http_status: int,
        path: str | None = None,
    ) -> None:
        self.code = code
        self.http_status = http_status
        self.field = field
        super().__init__(message, (field or "") if path is None else path)


class InvalidDay(GoalApiError):
    def __init__(self, message: str = "expected an ISO date (YYYY-MM-DD)") -> None:
        super().__init__(message, "day", code="invalid_day", http_status=400)


class DayNotFound(GoalApiError):
    def __init__(
        self, message: str = "frozen day plan not found", *, path: str | None = None,
    ) -> None:
        super().__init__(message, "day", code="day_not_found", http_status=404, path=path)


class InvalidFrozenData(GoalApiError):
    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field, code="invalid_frozen_data", http_status=422)


class StoreReadFailed(GoalApiError):
    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field, code="store_read_failed", http_status=500)
