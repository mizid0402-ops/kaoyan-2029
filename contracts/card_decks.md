# M59 概念卡册（P4c1-2）

M0 用 `reference.card_sources.<科目>.concept_v1: {path}` 登记工作区内的 UTF-8 YAML。
卡册按文件顺序给出候选，不写课程、学习记录或台账。

```yaml
schema_version: 1
cards:
  - card_id: sample-1
    question: 这个概念的必要条件是什么？
    answer: 说明必要条件，并区分它与充分条件。
    source: 合成示例
    knowledge_point_ids: [sample.point]
```

`card_id` 是本科稳定标识，匹配 `^[a-z0-9][a-z0-9_-]*$`，本科卡册内不得重复。
`source` 与 `knowledge_point_ids` 可省略；后者是非空文本列表，仅供选卡参考，不进入正式卡面。
去掉该字段后用 M58 校验非空卡片列表。重排只影响未来候选；删改卡册不改动已存正式课程。

## 公开端口（`ky.card_decks`）

- `load_card_deck(workspace, subject_id) -> list[dict]`：原样读取卡册。未登记、登记文件缺失或
  文件无效均报带路径的 `ContractError`，不当成空候选。
- `concept_subjects(workspace) -> list[str]`：按注册表科目顺序列出已登记概念卡源的科目。
- `deck_candidates(workspace, subject_id, *, limit=20) -> list[dict]`：按卡册顺序过滤正式课
  有效历史中本科概念卡板块已发的 `card_id`，取前 `limit` 张并保留参考字段。
- `deck_candidates_from_history(workspace, subject_id, history, *, limit=20)`：调用方已持有
  有效历史时复用同一候选算法，不重读正式课。
- `concept_task_cards(task) -> list[dict]`：用 M57 `task_blocks` 读取正式任务的概念卡面，
  没有概念卡板块时返回 `[]`。不查卡册；M45/M46 用它读取已发快照。

契约验收：`py -3.12 -m unittest tests.contract.test_card_decks`。
