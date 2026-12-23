# M73 教材建树接入端口

## 1. 用途与三步流程

把已登记教材的目录转成可核对的知识树骨架。先用 `ky subject add` 声明科目，在 M2 台账登记教材 PDF。
同一科可以接多本书，各用不同的书代号；模块不读取教材正文。

1. **开草稿**：`open` 先只读展示资料、目录来源、章列表、跳过数和树目标。核对后加
   `--confirm-sources`，写草稿，再按需人工改树或目标。
2. **预览并批准**：`preview` 校验并发布编号清单；核对后 `approve --preview N`。
   草稿有改动时重新预览和批准。批准不改正式文件。
3. **落地并复核**：`land` 按批准清单写正式文件，然后自动复核。被中断时重跑同一命令。
   `show` 检查预览、批准、作废原因与最近复核，`verify` 可重新复核正式文件。

## 2. 目录与骨架

优先使用 M49 `toc_entries` 的已验证目录索引；没有条目才读 M48 `outline_entries` 的 PDF 书签。
都为空时提示先用 `ky textbook-toc build --resource R`；资源、权限或 PDF 契约错误由 M48/M49 原样返回。

`skeleton_nodes(entries, *, subject_id, book, chapters, source, opened_at)` 返回 `Skeleton`：有序的
`nodes`、`chapters` 和 `skipped`。深度 0 为章，按全目录出现次序从 1 编号；章后的深度 1 为节，
在该章内从 1 编号。章范围是章序号闭区间，不给则选全书。标题原样照搬，不靠标题识别前言或习题。
深度 ≥ 2、第一章前的节、范围外的章和节按此优先级分别记录为 `deeper_level`、
`before_first_chapter`、`outside_chapters`；每条同时记录目录原题、PDF 页序和深度。

书代号 `B` 匹配 `^[a-z][a-z0-9]*$`。章 ID 为 `S.B.chNN`，节为 `S.B.chNN.sNN`，最少两位、
不足补零。章为 `scope: section`，节为 `scope: item`；无节的章本身是叶子。节点依次写入
`knowledge_point_id`、`title`、`status: extracted`、`source_kind: textbook`、`sources`、
`transition_history`、`scope`。引用带台账存储路径、摘要和 `locator: {page, section}`，其中 `section`
是目录原题。状态历史为 `raw → extracted`，`actor: human`（程序转录、人工批准），附开单 UTC 时间和
相同来源。章摘要每项为 `{ordinal, id, title, page, sections}`。

## 3. 模式与草稿

在开单、预览和首次落地前按当前注册表判断；模式不是草稿身份字段。

| 条件 | 模式 | 树目标与注册表操作 |
| --- | --- | --- |
| 无 `--view`，无生效树 | `new_tree` | 用新树目标；登记生效树，缺语法补 `flat` |
| 无 `--view`，已登记生效树，未登记大纲版本 | `extend_tree` | 使用已登记路径，不改注册表 |
| 无 `--view`，该科登记了大纲版本 | 拒绝 | 用 `--view` 另建教材树 |
| 有 `--view V` 和生效树，`V` 未登记 | `new_view` | 用新视图目标；登记教材视图，描述取台账标题 |
| `V` 已登记为本科的 `textbook_tree` | `extend_view` | 使用视图的树路径，不改注册表 |
| 有 `--view` 但本科无生效树，或视图种类、科目不匹配 | 拒绝 | 不写文件 |

新生效树的默认目标为 `data/structured_materials/S/knowledge_tree.yaml`，新视图的默认目标为
`data/structured_materials/S/textbook_B.yaml`。教材视图不能与本科生效树共用文件。
扩树先用 M4 读取已有树；重叠 ID 按章列出，请另选范围。
接入号 `tree-S-B-范围`，范围为 `all` 或 `A-B`，单章 `N` 记作 `N-N`。同号草稿不覆盖。
确认后通过 M66 在 `staging/intake/<接入号>` 下开 `textbook-tree` 草稿，身份为
`{subject_id, resource_id, book, chapters, view}`，来源为 `{textbook: R}`（M66 记录确认时间）。

- `draft/knowledge_tree.yaml`：新树为 `{schema_version: 1, items: [...]}`；扩树保留旧文档结构，
  在 `items` 或顶层列表尾部追加骨架。按键原顺序输出 Unicode YAML，不自动折行。
- `draft/targets.json`：`{"tree": "工作区相对路径"}`；新树可改，扩树必须等于已登记路径。
- `hints/toc.json`：`{source, entries}`，来源 `toc` 或 `outline`；每条为
  `{title, page, depth, used, reason}`。原子写入，仅供查阅，不参与作废判断；缺失时仍可预览，
  摘要的 `skipped` 为 `null`，显示“跳过：目录提示不可用”。

## 4. 预览、清单与批准

快照读取一次草稿输入。M4 解析树，检查 ID 唯一、科目命名空间、ID 语法、章级范围和结构。
生效树按科目档案语法（缺省按将登记的 `flat`），视图一律 `flat`。M3 严格校验所有引用；
引用本教材的 `locator.page` 须为 `1..PDF 页数` 内的整数，不要求和书签页相同。
扩树时每个已有 ID 的校验后节点必须原样保留，且已有叶子不得成为父节点。
目标须为工作区内用 `/` 分隔的相对路径。
检查失败不发布新预览。

树的原始草稿字节写入编号预览的 `files/knowledge_tree.yaml`；要登记时，用 M0 计算
`registry.after`。清单第一项是树的新建或替换，替换附 `before/` 前态快照；需登记时第二项
为注册表更新，附前态、改动键和插入原文行。`preview.md` 和终端使用同一份 `checklist.json`，
展示模式、资料、书代号、章范围、新增章节数、跳过数、排版重写提示和落地清单。
扩树时如果旧文档重新序列化即改变字节（例如存在注释），预览会提醒；旧节点仍须相等。

只有当前未作废预览可批准。已开始落地后不能重做预览或批准，应继续 `land`。

## 5. 落地与复核

M64 单元位于 `state.unit_landings`，单元键 `textbook-intake/<接入号>`。目标键
`textbook.reference` 指树文件，`textbook.registry` 须解析为同一主注册表。
发布 `plan.json` 前要求当前预览已获最近一次批准且未作废，按原序准备文件项。
发布后按固定清单续做，不重读草稿输入来决定写入什么；遇到不同于允许前态、后态的文件不覆盖。
不要用 `ky landing resume` 直接继续教材单，改用 `ky textbook-intake land`，以便落地后复核。

重新加载同一主注册表，按预览模式复核：`tree`（登记类型和路径、M4 解析及结构）、
`citations`（M3 严格校验）、`old_nodes`（扩树时核对前态节点与叶子，新树直接通过）。
结果各为 `{status, problems}`，状态为 `passed`、`failed` 或 `error`。M66 保存复核时间、预览号、
三项结果，仅落地后复核记录单元。单元已有完成标记且最近复核是同单元、同预览、三项通过时，
重跑直接返回已完成。

## 6. 命令与退出码

每个动作均可加 `--workspace <主注册表>`。`open` 可另加 `--chapters A-B` 或 `--chapters N`、
`--view V` 和 `--confirm-sources`。

```text
py -3.12 -m ky textbook-intake open --subject S --resource R --book B
py -3.12 -m ky textbook-intake preview <接入号>
py -3.12 -m ky textbook-intake approve <接入号> --preview N
py -3.12 -m ky textbook-intake show <接入号>
py -3.12 -m ky textbook-intake land <接入号>
py -3.12 -m ky textbook-intake verify <接入号>
```

退出码：`0` 成功，`1` 业务拒绝或复核不通过，`2` 契约、文件、落地冲突或复核错误，`3` 用法错误。
业务拒绝的 Python 接口为 `TextbookIntakeProblems(ValueError)`，逐条原因在 `problems`。

## 7. 不做的事

不做节内细化、教材—大纲映射文件、已确认内容序列的单元追加、OCR 或自动判定考纲。
