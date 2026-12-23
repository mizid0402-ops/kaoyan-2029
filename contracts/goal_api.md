# goal_api 只读 JSON 数据适配

## 1. 定位与边界

规范模块 ID 为 `goal_api`，属于九 展示域，实现位于 `ky/goal_api/`。
契约测试为 `tests/contract/test_goal_api.py`，登记到 `tests/blocks.yaml` 的 `goal-web` 块。
按用户 2026-12-17 决议 D4，仅从 `goal_delivery` 冻结目录读取数据并投影 JSON 字典。
模块不依赖 HTTP，不拼接 HTML，不写入学习状态。

## 2. 公开端口

```python
GoalApiError(ContractError)
DayView(subject_id: str, day: date, plan: dict[str, Any],
        draft: dict[str, Any] | None, template_text: str | None,
        template_data: dict[str, Any] | None = None)
list_subject_days(store_root: Path, *, subject_id: str) -> tuple[date, ...]
load_day_view(store_root: Path, *, subject_id: str, day: date) -> DayView
project_context(*, subject_id: str, days: Sequence[date],
                default_day: date | None = None) -> dict[str, object]
project_days(*, subject_id: str, days: Sequence[date]) -> dict[str, object]
project_day(view: DayView) -> dict[str, object]
```

`DayView.template_data` 默认 `None`，保留原 `goal_web.DayView` 五参数构造方式。
`goal_web` 公开转发同一类型和两个读取函数。

### 读取规则

目录为 `store_root/subjects/<subject_id>/days/<YYYY-MM-DD>/`。
日期列表升序列出含 `plan.json` 的合法 ISO 日期，科目日期目录缺失时返回空元组。
单日必须有 `plan.json`，JSON 顶层必须是对象，展示所需预算、通道、训练项和控速字段
须符合冻结格式。可选 `review_selected`、`card_selected`、
`excluded_unchecked_targets` 缺失时按空列表处理。

优先读取 `draft_accepted.json`，仅文件缺失时读取 `draft.json`。
草稿存在时必须为对象，`plan_id` 与计划一致，`items` 按 `requirement_id` 一对一关联训练项。
每项含 `variant_id`、`prompt`、`pass_criterion`。`load_day_view` 允许历史草稿仅含
单段 `explanation`、缺少 `lesson_blocks`，供旧 HTML 页面和 `goal-web render` 读取。
若项中存在 `lesson_blocks`，加载时仍校验其为固定顺序的四块讲义及字符串正文。
两份草稿均缺失时，`draft` 为 `None`。

`response_template.yaml` 缺失时两个模板字段为 `None`。
存在时由 `ky.models.load_yaml_text` 严格解析为对象，包含对象列表 `attempts`。
保留顶层元信息和全部 attempt 字段，YAML 原生日期转 ISO 字符串，保证 JSON 可序列化。
模板语法错误、重复键、结构错误均报错。
每个文件每次加载只读取一次，已接受草稿损坏时立即报错。

### 错误

所有读取错误继承 `GoalApiError(ContractError)`，带 `code`、`http_status`、
`field: str | None`，继续保留 `ContractError.message` 与 `path`。
`GoalApiError` 的可选参数 `path: str | None = None` 独立于 JSON 错误字段 `field`，
省略时回落到 `field or ""`。

| 公开错误子类 | code | http_status | field |
| --- | --- | --- | --- |
| `InvalidDay` | `invalid_day` | 400 | `day` |
| `DayNotFound` | `day_not_found` | 404 | `day` |
| `InvalidFrozenData` | `invalid_frozen_data` | 422 | 文件或字段路径 |
| `StoreReadFailed` | `store_read_failed` | 500 | 文件或目录路径 |

计划路径缺失返回 404。JSON/YAML 语法或结构错误、非法 UTF-8、草稿计划 ID 不匹配返回 422。
缺失计划时 `DayNotFound.message` 为 `frozen day plan not found`，`path` 为计划文件的
POSIX 路径，`str(exc)` 为 `<plan路径>: frozen day plan not found`，JSON 的 `field` 仍为 `day`。
文件或目录的操作系统读取失败返回 500。调用者可按类型或 `code` 区分。

## 3. JSON 投影

三个投影函数均返回 `api_version: 1`，结果与输入字典分离，调用不会修改输入。

### context

字段为 `api_version`、`subject_id`、`default_day`、`latest_day`、`day_count`、`read_only`。
日期用 ISO 字符串，`latest_day` 为最大日期，无日期时为 `null`。
`default_day` 使用显式参数，否则使用 `latest_day`。`read_only` 固定为 `true`。

### days

字段为 `api_version`、`subject_id`、`days`，日期字符串升序排列。

### day

`project_day` 严格要求每项草稿包含顺序正确、正文为字符串的四块 `lesson_blocks`。
历史单段草稿可通过加载，投影时报 `InvalidFrozenData`，对应 HTTP 422 `invalid_frozen_data`。

- 顶层标识为 `api_version`、`subject_id`、`day`、`plan_id`、`stage_id`，
  `stage_id` 映射计划的 `current_stage_id`。
- `budget` 包含 `available_minutes`、`allocated_minutes`、`unused_minutes`，
  `allocated_minutes` 映射 `total_allocated_minutes`。
- `pacing` 在未启用控速时为 `null`。启用时显式映射 `deadline_pacing` 的
  `deadline`、`mode`、`remaining_total_days`、`remaining_plan_days`、`buffer_days`、
  `remaining_requirement_count`、`remaining_requirement_minutes`、
  `recommended_daily_minutes`、`min_daily_minutes`、`budget_source`、`pace_status`、
  `gap_minutes`。
- `channels` 保留计划顺序，每项含 `id`（源 `channel`）、`allocated_minutes`、
  `selected_ids`、`deferred_ids`。
- `training_items` 保留计划顺序，每项含 `requirement_id`、`knowledge_point_id`、
  `channel`、`kind`、`estimated_minutes`、`reason`、`practice`、`lesson`。
  `practice` 显式映射 `practice_spec` 的 `mode`、`focus_action`、`focus_condition`、
  `focus_pass_anchor`、`focus_state`、`target_id`、`probes`。
  每个 probe 含 `requirement_id`、`knowledge_point_id`、`action`、`condition`、
  `pass_anchor`、`state`、`why`。缺少的 `reason` 或练习标量字段投影为 `null`，
  缺少 `probes` 时投影为空列表。
- `lesson` 按 `requirement_id` 关联草稿，草稿缺失时为 `null`。
  存在时含 `variant_id`、`lesson_blocks`、`prompt`、`pass_criterion`，
  源项有 `probe_prompts` 时额外投影该字段，每项保留 `requirement_id`、`prompt`。
  `lesson_blocks` 每项仅含 `id`、`content`，顺序为
  `concept`、`principle`、`worked_example`、`transfer_and_pitfalls`。
- `review_items`、`card_items` 分别对应计划 `review_selected`、`card_selected`，默认 `[]`。
  `excluded_unchecked_targets` 对应计划同名字段，默认 `[]`。
- `receipt` 包含 `available`、`template_text`、`structured`。
  `available` 表示模板文件已读取，后两项分别为模板原文和解析后的结构。
  模板缺失时为 `false`、`null`、`null`。

## 4. HTTP 集成与验收

`goal_web.create_server` 将三个投影分别用于 `GET /api/v1/context`、
`GET /api/v1/days`、`GET /api/v1/days/<YYYY-MM-DD>`。
响应类型为 `application/json; charset=utf-8`。
错误结构为 `{"error": {"code": "...", "message": "...", "field": null}}`。
日期必须是规范 ISO 日期。非 GET 方法返回 405 `method_not_allowed`。
未知 API 路由返回 404 `not_found`，这两类 HTTP 错误的 `field` 为 `null`。

```powershell
py -3.12 -m unittest tests.contract.test_goal_api tests.contract.test_goal_web tests.contract.test_select_tests tests.contract.test_dependency_rules
```
