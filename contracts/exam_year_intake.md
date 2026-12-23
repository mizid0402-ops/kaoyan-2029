# M67 年度真题接入端口（J2b）

实现：`ky.exam_year_intake`，M14 入口：`py -3.12 -m ky intake`。只接 `question_source: full_exam`
的科目；卷键为 `(subject_id, exam_year, paper_source)`，出题单位省略时是 `national`。接入号为
`exam-<科目>-<出题单位>-<年份>`。

## 命令及接口

每个动作末尾均可加 `--workspace <主注册表>`，使用 M0 的常规注册表选择规则。

```
open exam-year --subject S --year Y [--paper-source SRC] --paper ID --answers ID
               [--confirm-sources]
preview <接入号>
approve <接入号> --preview <号>
show <接入号>
land <接入号>
register <接入号>
verify <接入号>
```

- `open_exam_year(ws, *, subject, year, paper, answers, paper_source="national", confirm=False)`
  返回摘要对象。两份资料必须已在台账，显示可信级别、权利、可结构化范围。按形状、已登记索引
  内容头、批次清单查重。仅确认后开单并写起点文件。
- `preview_exam_year(ws, intake_id)` 返回清单对象。试算和校验完全通过才发布快照和清单。
- `approve_exam_year(ws, intake_id, preview_id)` 返回 `None`。只批准当前且未作废的预览。
- `show_exam_year(ws, intake_id)` 返回接入记录，附 `approved`、`stale`、`stale_reasons`。
- `land_exam_year(workspace_path, intake_id)` 自动落地或续做，再复核。返回复核对象，附
  `already_completed`（复用已有通过复核时为 `true`）；这项标志不写入接入记录。
- `register_exam_year(ws, intake_id)` 返回 `written` 或 `already`。核对手工复制后只写注册表。
- `verify_exam_year(workspace_path, intake_id)` 返回复核对象。重新加载主注册表，不复用登记前的
  `Workspace` 对象。

`intake_main(argv: list[str]) -> int` 由 `ky.exam_year_intake.cli` 提供。退出码：
`0` 成功；`1` 业务核对不通过（Python 试算/写端口抛 `IntakeProblems`，含 `problems`）；
`2` 参数、注册表、无法读取或解析文件、登记或落地冲突等契约错误。`verify` 和 `land` 复核后报告
三项检查的状态，以 `error` 对应 2、`failed` 对应 1；三项 `passed` 对应 0。

## 草稿角色

在 M66 的 `draft/` 编辑，正式参考文件在此阶段不改。

| 文件 | 填什么 |
|---|---|
| `shape.yaml` | M5′ 该科完整形状。开单时若已登记则复制原文；保留旧各卷，只新增本卷。 |
| `index.json` | M5 本卷索引，归属字段可留空。`provenance.paper/answer.resource_id` 对应开单确认资料。 |
| `batches.yaml` | M6 完整批次清单。开单时复制已登记的原文；只在末尾追加一批，其余内容含全局编码者、置信权重、rollup 和 `meta` 不变。 |
| `coders/<编码者>.json` | 每个登记编码者一份 M6 `meta` 和 `entries`；批次中填这些文档的**正式工作区相对目标**。 |
| `targets.json` | `index` 是本卷新索引的正式工作区相对目标。未登记该科形状时另填 `paper_shape`。开单只放空值模板。 |

`hints/` 是助手线索目录，不参与试算、落地或作废。未填的草稿角色、字段、题号按文件和字段报出。
正式注册表必须已配置 `reference.weight_batches`、`reference.topic_weights` 才能预览，二者均整文件替换。
首次登记形状、追加索引由 M0 `prepare_registration` 试排，遵守 M0 已支持的 YAML 布局。
例如新科目形状可加到已有的非空块式 `reference.paper_shapes`；M67 不自行构造缺失或流式父映射。

## 试算与核对

1. 读取台账、正式形状、旧批次清单、正式权重、科目已登记索引和草稿。检查只增加目标卷、批次、
   索引内容头和确认的两个资料 ID。
2. 按清单涉及科目读取有效树，以正式相对路径为键组装 M6 输入：旧批次取正式编码文档，新批取草稿。
   一次 `aggregate_topic_weights`，只给本卷索引内存副本填写分布，拒绝 `missing` / `rejected`。
3. 以最终文件建立 M0 候选视图，跑 M5′ 和 M5。卷面题号集合须等于索引、也等于**每个**编码者的
   题号集合（报重复、缺、多）；M6 `per_question` 的旧键及分布不变，新增键恰好覆盖本卷题号。
4. 试排登记、保存清单及快照。形状、批次清单、编码文档保留草稿原字节；索引和权重以 UTF-8、
   双空格缩进、LF 输出，索引无末尾换行，权重有末尾换行。

## `checklist.json`（唯一清单来源）

- `schema_version: 1`、`intake_id`、`preview_id`、`identity`（卷键对象）。
- `summary`：`sources`（台账资料与使用范围）、`question_count`、`question_types`（题型到题数）、
  `known_marks`、`unknown_marks`、`unconfirmed_answers`（非 `official` / `cross_checked` 的题号）、
  `coder_disagreement`（各编码者节点集合全同 `same` / 不同 `different` / 有人弃权 `abstained`，题号列表）。
  `topic_weights` 列 `new_batch`、`added_questions`、本科权重差值绝对值最大的至多 5 个 `largest_changes`。
- `items` 有序：每条含 `step`（从 1 计数）、`operation`、`source`、`target`、`before`（只新建为 `null`）。
  `source`、`before` 相对接入目录；`target` 相对正式工作区。
  顺序是各编码文档（`create`）、形状（`replace`，首次 `create`）、索引（`create`）、批次清单（`replace`）、
  权重（`replace`）、注册表（`register`）。注册表项另有 `changed_keys` 和 `inserted_lines`（试排后新增或
  因插入而变化的原文行，含原换行；例如流式列表闭合符移到新行）。
- `old_indexes`：本科原已登记索引的正式相对路径 → `previews/<号>/before/old_indexes/…` 字节快照路径。

终端和 `preview.md` 从同一清单渲染。批准前保留正式前态；批准后只认可清单里记录的前态与准确的
最终字节。暂停每日运行，批准后推荐用 `land` 写入、续做和复核；中断重跑同一命令。使用同一主注册表，
三项复核通过后恢复每日运行。

## 自动落地（J3）

在 `Workspace.write_target("state.unit_landings")` 下使用 M64 单元 `intake/<接入号>`：

1. 无 `plan.json`：只接受年度卷，且 M66 的最近批准号等于当前预览号、`preview_state.reasons` 为空。
   不满足则 `IntakeProblems` 点名原因，不写入。手工已复制一部分也可接手，只要各正式目标都是前态
   或本预览的后态。按 `checklist.items` 原序逐项构建 `file_item`，用 `source` 的原字节作为后态、
   用 `before` 的原字节或 `null` 作为前态；发布清单后续做，注册表最后写。
2. 有 `plan.json`、无 `done.json`：不再检查预览状态或读取 `draft/`，直接按清单续做。
   M64 跳过后态，写入前态，遇到第三种字节报目标摘要和项号、退出 2；不回退已写项。
3. 有 `done.json`：不再写正式文件。仅当 `verification.unit` 为本单元、`preview_id` 等于最近批准号
   且三项均为 `passed`，直接报告“已完成”（退出 0，不重算、不改记录）。其他情况只复核。

M67 的 `FileTarget` 使用 `intake.registry`（登记项）和 `intake.reference`（其他项），这不是工作区
注册表键。解析按 M67 的工作区相对路径规则，不要求目标存在；登记项必须解析为本次主注册表路径。
`plan.json` 一旦存在，`preview`、`approve`、手工 `register` 都拒绝并提示改用 `ky intake land`。
通用 `ky landing resume` 对 `intake` 单元只提示，不执行续做。

## 登记与复核

未开始自动落地时，可用手工备用路径：按清单逐项复制，替换前先核对前态；注册表不要手贴或手工复制，
用 `register`。**仅手工路径**中途出错时按清单逆序回退：只回退已落地且仍等于最终字节的条目，用
`before` 恢复替换项和已经登记的注册表，删除已落地的只新建项；第三种字节不覆盖。最后执行 `verify`。

`register` 要求当前预览就是最近批准的编号、没有作废原因，且注册表之前的每条正式目标已等于冻结
字节。未复制完点名未完成目标，退出 1。以清单中存下的注册表前态和 `registry.after` 构造
`RegistrationChange`，不现场重新试排。M0 写入返回 `written`，已经同样登记返回 `already`；
注册表是第三种字节则报冲突、退出 2，不覆盖。

`verify` 从正式注册表按内容头卷键唯一找到新索引且路径必须等于清单目标，跑 M5；用正式数据重算
M6 并按 `aggregate_topic_weights.py --check` 语义比较（JSON 类型、列表顺序、数值相同；对象键顺序
和文本排版无关）；再对照 `before/old_indexes/` 检查旧索引原字节。三项各记录 `status` 和 `problems`，
连同 `preview_id` 和 `verified_at` 写到接入记录的 `verification`，失败也保留结果。`land` 写完后
重新加载同一主注册表，复用上述三项检查，并在 `verification` 中附上 `unit: intake/<接入号>`。

不做：自动回退、台账追加、OCR / 答案抽取、模型调度、在线取件、改有效树。
