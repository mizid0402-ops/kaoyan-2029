# M62 学习上下文读取端口

本模块属于学习记录域，实现位于 `ky/learning_context/`。M62 通过 M34 和 M35 的公开端口读取
学习记录与诊断，不修改学习记录、掌握状态或复习状态。

## 公开端口

```python
planning_learning_context(workspace: Workspace, as_of: date) -> dict[str, Any] | None
```

- 参数无效时抛出 `ContractError`：`workspace` 不是 `Workspace` 实例时，字段路径为 `workspace`；
  `as_of` 的类型不是 `date`（包括传入 `datetime`）时，字段路径为 `as_of`。
- `state.learning_notes` 和 `state.diagnostics` 都没登记时返回 `None`；否则返回以下两个字段：
  - `notes`：已登记时取 M34 `learning_context(workspace, as_of=as_of)` 的 `notes`，
    未登记时为 `[]`。
  - `diagnostics`：已登记时取 M35 `diagnostic_context(workspace, as_of=as_of)` 的返回值，
    未登记时为 `None`。

## 消费方

M19（规划）、M28（节奏复盘）、M33（今日视图）、M36（每日学习内容）、M44（复习会话）和 CLI。
