# M61 学习状态读取端口

本模块属于复习与掌握大块，实现位于 `ky/learning_state/`。每日学习（M45/M47/M55）与展示
（M15）消费同一快照规格。M61 只读来源，不写入投影，也不计算学习建议。

## 公开端口

`read_learning_state(workspace: Workspace) -> LearningState` 通过以下公开来源端口读取，每个来源只读一次：

- `ReviewShardStore.read_state_sources()`：复习队列。
- `ky.learning_state.plan_sources.read_plan_state_sources(root)`：当前日计划、完成事件和冻结事件。
- `RoutePlanStore.read_state_sources()`：已登记 `state.routes` 时读取当前路线。
- `load_availability_with_source(path)`：已登记 `state.availability` 时读取可用时间。

`LearningState` 是冻结的数据类：

| 字段 | 类型 | 含义 |
|---|---|---|
| `review_items` | `tuple[ReviewItem, ...]` | 复习队列中的项目 |
| `day_plans` | `tuple[DayPlanRecord, ...]` | 当前版本的日计划 |
| `completions` | `tuple[CompletionEvent, ...]` | 已存完成事件 |
| `freeze_events` | `tuple[FreezeEvent, ...]` | 已存冻结事件 |
| `route` | `RoutePlan \| None` | 当前路线；未登记或没有当前路线时为空 |
| `availability` | `Mapping[date, int]` | 按日记录的可用分钟；未登记时为空映射 |
| `state_inputs` | `Mapping[str, str]` | 来源路径与来源端口提供的 SHA-256 |
| `freeze_events_latched` | `bool` | M27 `latch_active(freeze_events)` 的结果 |

`state_inputs` 的键为 `<注册表键>/<相对该存储根的路径>`，使用 POSIX 分隔符。存储键包括
`state.review_queue`、`state.plans`、`state.routes`；可用时间单文件以其父目录为根，键为
`state.availability/<文件名>`。同一路径只列一次，按键排序；摘要由来源端口随解析对象提供。

`freeze_events_latched` 只表示追加式事件历史中是否有尚未解除的冻结锁存。不表示某个具体日期
已冻结；按日冻结还取决于查询日期和复习队列。
