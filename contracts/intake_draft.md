# M66 接入草稿端口（J2b）

实现：`ky.intake_draft`。M66 管理接入身份、可编辑文件、预览快照、批准历史和复核结果，
不解释业务身份、资料角色或草稿文件格式；这些由调用方定义。

## 存储

```
<ws.staging>/intake/<intake_id>/
  record.json
  draft/                 用户编辑；文件新增、删除和字节变化均参与作废判断
  hints/                 助手线索；不作草稿输入、不用于作废判断
  previews/<preview_id>/
    inputs/              保存试算时读取的 draft 文件及原始字节
    files/               调用方产出的最终字节
    before/              要替换的正式前态；可带业务复核所需的只读基准
    registry.after       准备好的注册表后态字节
    checklist.json       最终清单；其中 items 为 M66 共用的最低字段约定
    preview.md           以清单渲染的人读版
```

`record.json` 为 UTF-8 JSON 对象：

| 字段 | 含义 |
|---|---|
| `schema_version` | `1` |
| `intake_id` | 单目录名，由业务模块生成；小写 ASCII 字母、数字、`-`、`_`，首字符是字母或数字 |
| `kind`, `identity` | 业务类型、业务身份对象 |
| `sources` | 调用方的资料角色与 ID；附带 UTC ISO 8601 `confirmed_at` |
| `current_preview` | 当前预览号（递增正整数），尚无则 `null` |
| `approvals` | 依次追加 `{preview_id, approved_at}`；时间为 UTC ISO 8601 |
| `verification` | 调用方结果对象或 `null`；发布新预览时重置 |

助手线索目录叫 `hints/`（不用 `aux`：它是 Windows 保留设备名）；程序可取 `Draft.hints`。

## 公开接口

- `open_draft(ws, intake_id, *, kind, identity, sources, initial_files) -> Draft`：只新建。
  `initial_files` 是 `draft/` 相对路径到字节的字典。已存在同号草稿则报 `ContractError`，不覆盖。
- `read_draft(ws, intake_id) -> Draft`：返回带 `workspace`、`path`、`record` 及 `hints` 属性的对象。
  一次操作使用同一对象；持久记录更新后应重新读取，不原地改旧对象。
- `draft_inputs(draft) -> dict[str, bytes]`：只读取 `draft/` 内的文件。
- `prepare_preview(draft) -> ContextManager[PreparedPreview]`：分配下一个编号，返回
  `preview_id` 及暂存 `path`，供调用方写 `files/` 并按候选文件路径校验。
- `save_preview(draft, prepared, *, inputs, before, registry_after, checklist, summary) -> int`：
  在 `prepare_preview` 上下文中发布完成的快照，返回预览号。`inputs`、`before` 的键相对各自目录；
  `registry_after` 是字节，`checklist` 是对象，`summary` 是 Markdown 字符串。
- `preview_state(draft) -> PreviewState`：返回 `preview_id`、`approved`、`reasons`、`checklist`、
  `copied_targets`（已等于最终字节的正式目标）、`registry_conflict` 与登记项 `registry_bytes`
  （前态、后态的字节对；无登记项时为 `None`）。
- `approve_preview(draft, preview_id) -> None`：仅当前预览且未作废才追加批准；
  标号不符或作废报 `ApprovalError`（`ContractError` 子类）。
- `record_verification(draft, verification) -> None`：只更新复核结果。复核记录可带 `unit`。

## 发布和作废

开单在接入根内完成待发布目录，再把目录移到接入号位置。预览在接入目录内暂存，全部快照和清单
写完后移到正式预览号目录，**最后**用 `replace_bytes` 更新 `record.json`。校验失败或快照未写完
不更新指针；若目录已写完而指针更新失败，留下的编号不可批准，下次不复用编号。批准和复核也用
`replace_bytes` 更新记录。

`checklist.items` 中，每项至少含 `operation`（`create` / `replace` / `register`）、`target`
（工作区相对路径）、`source`（接入目录相对路径）、`before`（接入目录相对路径；只新建为 `null`）。
`preview_state` 按下列规则逐字节核对并在 `reasons` 点名：

1. `draft/` 和 `inputs/` 文件或字节不同；`hints/` 不比较。
2. 替换项或登记项与 `before` 不同。批准后，目标已等于同一预览的最终字节不算作废，否则手工落地
   到一半就无法完成登记。
3. 只新建项出现既非“尚不存在”也非批准版最终字节的内容。批准前也不能把已经被其他内容占据的
   目标当作有效预览。

`approved` 只表示最后的批准指向当前预览，是否仍有效需同时核对 `reasons`。冻结预览不是自动落地
或续做机制；M66 不写正式目标。
