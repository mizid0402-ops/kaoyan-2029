"""M43 moves and LIFO undo; contracts/timetable_changes.md.

Public ports: move_course, undo_course_move. Calendar is an M18 public-port argument;
this module never imports or reloads M18. HTTP supplies its current snapshot once.
"""

from datetime import date

from ky.models import ContractError
from .storage import change_root, identifier, publish_course_changes


def _integer(value, name):
    if type(value) is not int or value < 1:
        raise ContractError("节次和节数必须是正整数", name)
    return value


def _check_request(request):
    if not isinstance(request, dict) or set(request) != {
            "origin", "source_date", "source_period", "target_date", "target_period", "count"}:
        raise ContractError("调课参数无效", "request")
    for key in ("source_date", "target_date"):
        try:
            value = request[key]
            if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                raise ValueError()
        except ValueError as exc:
            raise ContractError("日期格式无效", key) from exc
    for key in ("source_period", "target_period", "count"):
        _integer(request[key], key)
    origin = request["origin"]
    if (not isinstance(origin, list) or len(origin) != 4 or not isinstance(origin[0], str)
            or type(origin[2]) is not int or origin[2] < 0):
        raise ContractError("课程标识无效", "origin")
    try:
        date.fromisoformat(origin[1])
    except (ValueError, TypeError) as exc:
        raise ContractError("原始课程日期无效", "origin") from exc
    _integer(origin[3], "origin.period")


def _ready(workspace, calendar, request_id, request, expected_sources):
    identifier(request_id)
    change_root(workspace, writing=True)
    state = getattr(calendar, "course_changes", None)
    if state is None:
        raise ContractError("尚未登记调课记录目录", "state.timetable_changes")
    existing = next((event for event in state.events if event["id"] == request_id), None)
    if existing:
        if existing["request"] != request:
            raise ContractError("该调课操作已用于不同内容，请刷新", "request_id")
        return state, True
    if expected_sources is not None and dict(calendar.sources) != expected_sources:
        raise ContractError("课表已变化，请刷新后再调课", "snapshot")
    return state, False


def _source_slots(calendar, request):
    day = date.fromisoformat(request["source_date"])
    all_slots = calendar.course_slots(day)
    first = next((slot for slot in all_slots if slot.key == tuple(request["origin"])
                  and slot.period == request["source_period"]), None)
    if first is None:
        raise ContractError("原位置没有这节课，请刷新课表", "source")
    selected = []
    for offset in range(request["count"]):
        slot = next((item for item in all_slots if item.semester == first.semester
                     and item.origin_day == first.origin_day
                     and item.course_index == first.course_index
                     and item.origin_period == first.origin_period + offset
                     and item.period == first.period + offset), None)
        if slot is None:
            raise ContractError("整段课程已被拆开，请选择单节移动", "count")
        selected.append(slot)
    return selected


def move_course(workspace, calendar, request, *, request_id, expected_sources=None):
    _check_request(request)
    state, repeated = _ready(workspace, calendar, request_id, request, expected_sources)
    if repeated:
        return state.revision
    selected = _source_slots(calendar, request)
    target = date.fromisoformat(request["target_date"])
    semester = next(term for term in calendar.timetable.semesters
                    if term.label == selected[0].semester)
    if not semester.week1_monday <= target < semester.end_exclusive:
        raise ContractError("目标日期超出本学期，不能跨学期调课", "target_date")
    school = calendar.schools[semester.school]
    periods = range(request["target_period"], request["target_period"] + len(selected))
    if any(period not in school.periods for period in periods):
        raise ContractError("目标时段放不下这段课，请改选单节或其他时段", "target_period")
    if (request["source_date"] == request["target_date"]
            and request["source_period"] == request["target_period"]):
        return state.revision
    keys = {slot.key for slot in selected}
    conflicts = [slot for slot in calendar.course_slots(target)
                 if slot.key not in keys and slot.period in periods]
    if conflicts:
        raise ContractError("目标时段已有课程：" + "、".join(dict.fromkeys(
            slot.name for slot in conflicts)), "target_period")
    changes = [{"origin": list(slot.key), "from": [slot.day.isoformat(), slot.period],
                "to": [target.isoformat(), period]} for slot, period in zip(selected, periods)]
    if all(row["from"] == row["to"] for row in changes):
        return state.revision
    event = {"id": request_id, "kind": "move", "request": request,
             "changes": changes, "undo_of": None}
    publish_course_changes(workspace, state, [*state.events, event])
    return state.revision + 1


def undo_course_move(workspace, calendar, *, request_id, expected_sources=None):
    state, repeated = _ready(workspace, calendar, request_id, {"action": "undo"}, expected_sources)
    if repeated:
        return state.revision
    if not state.active_moves:
        raise ContractError("没有可撤销的调课", "undo")
    previous = state.active_moves[-1]
    changes = [{"origin": row["origin"], "from": row["to"], "to": row["from"]}
               for row in previous["changes"]]
    event = {"id": request_id, "kind": "undo", "request": {"action": "undo"},
             "changes": changes, "undo_of": previous["id"]}
    publish_course_changes(workspace, state, [*state.events, event])
    return state.revision + 1
