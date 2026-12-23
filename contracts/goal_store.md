# 端口规格：逆向状态存储（goal_store）

`goal_store` 仅持久化阶段决议与冻结日计划。M82 作答事实由 `learner_profile` 统一负责，
`goal_store` 通过其公开端口读取证据日志。所有存储路径都相对于调用方提供的 `store_root`，
落地清单默认写入 `store_root / "landings"`。

## 文件布局

- `subjects/<subject_id>/stage_decisions/<decision_id>.yaml` 保存只写一次的阶段决议。
- `subjects/<subject_id>/days/<YYYY-MM-DD>/plan.json` 保存只写一次的日计划映射。

ID 必须匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]*$`，且不能是 `.` 或 `..`。JSON 使用 UTF-8、`ensure_ascii=False`、`sort_keys=True`、`indent=2` 并以换行结尾。YAML 使用 UTF-8，加载时通过 `ky.models.load_yaml_text` 拒绝重复键。

## 数据模型

`StageDecisionEvent`、`ResponseReceipt` 和 `GoalSubjectState` 是 frozen dataclass。序列字段使用 tuple。响应 attempt 使用 M82 的公开记录类型 `AttemptEvidence`。

阶段决议的 `schema_version` 必须是严格整数 `1`，`kind` 固定为 `stage_decision`。图、台阶、科目与版本必须匹配传入的公开对象。日期必须是严格 `date`，原因必须非空白。`to_stage_id` 必须存在。`init` 不含来源台阶、建议和补枝要求。其他决议必须提供有效来源台阶、建议台阶和建议决策。只有 `remediate` 可以携带非空且无重复的图内要求 ID。

回执的 `schema_version` 必须是严格整数 `1`，`kind` 固定为 `goal_response`。回执、计划和图字段必须有效并匹配图。日期必须是严格 `date`。attempt 必须为非空 tuple，ID 唯一，并由 M82 `validate_records` 校验。

## 公开端口

```python
load_subject_state(store_root, *, subject_id, graph, ladder, profile_root=None)
load_day_plan_mapping(store_root, *, subject_id, day)
validate_response_receipt(receipt, *, graph)
prepare_stage_decision(store_root, event, *, graph, ladder, landing_root=None)
prepare_day_plan(store_root, plan, *, landing_root=None)
resume_goal_unit(store_root, unit, *, landing_root=None, dry_run=False)
```

`load_subject_state` 按 `(effective_on, decision_id)` 排序并校验决议链。首条必须为 `init`，
后续来源必须等于前一决议的目标台阶，日期不得倒退。当前台阶由最后一条决议推导，补枝 ID
仅在最后决议为 `remediate` 时激活。缺少决议时抛 `ContractError`。`profile_root` 必须为
`Path` 或 `None`，省略时回落到 `store_root`，证据读取委托
`learner_profile.load_step_evidence`。

`prepare_stage_decision` 使用单元键 `goal/<subject_id>/decision/<decision_id>`。`prepare_day_plan` 使用 `goal/<subject_id>/plan/<YYYY-MM-DD>`。所有单元通过 M64 `prepare_unit` 准备，`resume_goal_unit` 通过 M64 `resume_unit` 续做。

准备决议时，通过 M64 `open_units(landing_root)` 检查未完成单元。同科目若存在非当前单元的未完成决议，必须先续做该决议才能准备另一决议。拒绝时抛出路径为 `landing_root` 的 `ContractError`，消息指出需先续做的单元。同一单元的幂等重复准备可继续。

准备非 `init` 且非幂等重跑的新决议时，已有决议必须非空。将已有决议与新决议一起按 `(effective_on, decision_id)` 升序排序，再校验完整候选链。同日决议可以插入已有决议之间，只要排序后首条为唯一的 `init`、台阶连续且日期不倒退；破坏候选链时抛出带决议路径的 `ContractError`。

所有契约错误使用带字段或文件路径的 `ky.models.ContractError`。M64 未知后态使用 `LandingConflict`。
