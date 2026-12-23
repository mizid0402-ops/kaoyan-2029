# 开新阶段：写阶段提案与分日大纲（M45 `open-stage`）

给写 `proposal.json` 与 `outline.json` 的人（决策者或 AI）看。用户已决定开下一阶段并登记了决定
（`ky daily-routine decide-stage`），运行器当天拉取后的 `prepare(D)` 因此停在 `needs_user`（`needs_new_stage`
为真，`pack.todo` 第一行是“已登记开新阶段决定：先运行 open-stage，现在不要写 bundle”）。你的产出是两个
文件，写完交给 `ky daily-routine open-stage` 执行；**不要写 `bundle.yaml`，不要自己提交 M37 / M42**。
规格见 `contracts/daily_routine.md`「开新阶段」。

## 你拿到什么
- `staging/daily_routine/<D>/pack.json`：`stage.relay`（每科必须先接上的范围）、`stage.stage_input_path`（预建的
  M37 输入包路径）、`budget`（各科当天新学分钟）、`stage.carryover`。
- M37 输入包（`stage.stage_input_path`）：`context.knowledge_points`（按知识树文件顺序列出，含 `day_assessable`）、
  `context.materials`（登记教材）、`context.existing_content_history`（已有正式课程）、`context.daily_budget`。
- 只用运行器当天拉取后生成的 pack：不要提前手工 `prepare(D)` 再开阶段——前一天的心得可能还没拉取，
  科目会被误判为没学。运行器当天若已因连续 3 次报错停下（`staging/daily_run/<D>.json` 的 `markers.halt_reason`
  非空），pack 不会再更新：先运行 `py -3.12 -m ky daily-run --retry` 让它重新拉取、prepare；`open-stage` 做完后
  若又停了，同样先 `--retry`。

## 先排 relay，再按知识点树推进
1. **大纲前几天逐字接上 `stage.relay`**（T8，不可跳过）：每科从窗口第一天起连续写 relay 里该科的范围，文字原样
   照抄；`studied_scopes` 与 `scopes` 两种读法任选其一（`open-stage` 两种都接受）。relay 不够长时，之后接着往下排。
2. **之后每科按树推进**：从“已学最后一个知识点”之后，按 `data/structured_materials/<科目>/knowledge_tree.yaml`
   （即输入包 `context.knowledge_points`）的先后顺序，选下一批 `day_assessable` 的知识点。
   “已学最后一个知识点”取输入包 `existing_content_history` 里各课的 `knowledge_point_ids`（最后一课的最后一个）。
   已学过的知识点不重复排新课（复习归复习队列）。
3. **多门课程合在一科的**（例如 408 由数据结构、组成原理、操作系统、网络四门合成）：继续**当前这门**，在树里这门的
   范围内从当前位置往后排；这门学完再按树的顺序进下一门。“当前这门”取已学最后一个知识点在树里所属的顶层分支，
   不写死科目名。
4. 没有学习顺序的科目（树里只有结构节点，例如英语）：按用户在决定里说的做；没说就沿用该科目前的每日安排方式，
   不凭空编知识点。

## proposal.json
- 形状按 M37 校验（`ky/initial_stage/validation.py`）：精确字段 `schema_version, kind, input_id, plan_id, note_id,
  source_kind, start, end_exclusive, available_minutes, overall_route, phases`。`input_id`、`plan_id`、
  `available_minutes` 会由程序按提案自己的窗口重建输入后刷新，你照抄预建输入包里的值即可。
- `start` 必须等于 D；`end_exclusive` 按用户定的阶段长度写（用户没说就用预建输入包的窗口，即被延续计划原定
  相位的长度）。`note_id` 用预建输入包里的。
- 每个内容项的 `estimated_minutes` 不超过该科窗口内的新学预算合计；引用只用登记教材的页序（PDF 页序）或原文
  完整子串。

## outline.json
- 精确字段 `stage_key, title, start, end_exclusive, days`：`start` 等于 D，`end_exclusive` 不晚于提案的
  `end_exclusive`，`days` 逐日覆盖 `[start, end_exclusive)`，每天每科一条 `{subject_id, scope}`，科目都在提案
  相位的内容项里。`stage_key` 随便写占位——程序按新阶段的真实键改写。
- 写完先 dry-run：`py -3.12 -m ky daily-routine open-stage --date D --proposal proposal.json --outline outline.json --dry-run`，
  通过后再去掉 `--dry-run`。

## 滑块路径：写 `slider.json` 代替 `outline.json`（pack 里有 `stage.slider_prebuild` 时）
新阶段按"块"排程（规格 `contracts/slider_stage.md`；细则 `review/rounds/2026-11-19-滑块排程-细则.md`）：每科一串不带日期的块，
前 L 块是学习块、后 R 块是复习块，**N = L + R 块，每个启用科目都恰好 N 块**。L、R、缓冲天数、窗口末日、每天可用分钟都已由程序
算好放在 `stage.slider_prebuild`（同一份在 `slider-context.json`），**照抄，不自己算**。滑块计划取代 `outline.json`：基线大纲由程序按块清单生成。
- **命令**：`py -3.12 -m ky daily-routine open-stage --date D --proposal proposal.json --slider slider.json --dry-run`（`--slider` 与 `--outline` 二选一），通过后去掉 `--dry-run`。
- **`stage_key` 先写占位**（格式合法即可，如 `self_report/` + 32 个 `0` + `/1/0`），程序采用阶段后按真键改写。
- **块清单**：每科 `blocks` 的 `seq` 从 0 连续；前 L 块 `kind: learn`，后 R 块 `kind: review`；每块 `scope`（非空文字）、`stage_item_index`（指向提案相位 `content` 的下标，且该项科目就是本科）、
  `minutes`（≥ 1 的整数，名义分钟）、`origin`。**relay 块排最前**：该科 relay 所选读法去掉 `excluded_relay` 项后的前 `min(项数, L)` 项，`origin: relay`，`scope` 逐字照抄；
  再往后是你按知识点树排的 `origin: plan` 块；relay 超出 L 的部分程序会写进 carryover 交下一阶段，**不要塞进块清单**。
- **学习块**每块一个学习范围（按第 2 点的树推进规则）；**复习块**每块是一份该科的综合复习范围，`scope` 写成"复习：<本阶段学习块范围> 综合（第 i/R 块）"这样的说明文字，不预定具体题目。
  英语等词汇科目每块 = 一批新词，`scope` 是固定说明文字，块不预定具体词。
- **内容项与块对得上**：提案相位里，学习块指向的内容项 `quantity` = 指向它的块数；复习块指向**单独的复习内容项**（`activity` 如"本阶段综合复习"），`quantity` = 它的块数（= R），
  `estimated_minutes` = 这些块名义分钟之和。计划里用 `review_item_indexes`（升序、无重复）列出哪几个内容项是复习内容项：复习块只指向它们，学习块不指向它们。
- **分钟上下限**：每块 `minutes` 不超过它的投影日（`start + seq`）该科新学预算（`slider_prebuild.daily_minutes[i].new_minutes_by_subject`）；每科学习块分钟之和不超过前 L 个投影日预算之和，复习块同理对后 R 天。
  某天某科预算为 0 时，那天该科的上限改取该科快照内非零预算的中位数（偶数个取较小的中间值），记进 `minutes_substituted`（`{date, subject_id, from: 0, to}`，按日期、科目升序），
  必须恰好等于按这条规则重算的结果；没有预算为 0 的日子就写 `[]`。
- **窗口**：提案 `end_exclusive` = `slider_prebuild.window_end_exclusive`；计划里的 `planned_days`、`planned_end_exclusive`、`buffer_days`、`window_end_exclusive`、`daily_minutes`、`learning_days`、`review_days`、`parameters`
  都抄预建包；提案只写**一个相位**，`start` 等于 D。`succeeds`（接替旧阶段时沿用旧窗口末日）由决策者给，决定里没有就写 `null`。
- **`excluded_relay` 照抄决策者给的清单，不增不删**（形状 `{subject_id, source_date}`，按科目、日期升序）；没有清单、或不是接替阶段就写 `[]`。清单里的范围不作学习块，内容并入该科复习块。
- **措辞**：块的 `scope`、提案的 `overall_route` 里不要写"已学会 / 已掌握 / 已完成"，课程发布不等于学过。
- 滑块阶段用完之后的下一个阶段同样走 `decide-stage` → `open-stage`（积压学习块会作为 relay 的 `backlog` 来源接上），**不在每日 bundle 的第 5 节里开**。
