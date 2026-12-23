# 端口规格：可恢复单元落地（M64）

## 1. 用途与布局

调用方先算完一个独立单元的全部写入，再持久化清单。首次落地和中断后续做走同一个端口。
M64 不解释科目、日期、复习或资料接入；调用方提供根目录和目标类型表。

`UnitKey(namespace: str, parts: tuple[str, ...])` 是冻结值，至少有一个 `parts` 段。命名空间
及各段均须匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]*$`（不含 `.` 或 `..`）。`as_text()` 用 `/`
连接各段，`UnitKey.parse(text)` 执行反向转换。目录为 `<root>/<namespace>/<parts...>/`：

- `plan.json`：清单，只写一次。
- `done.json`：所有项确认处于写后态后只写一次；内容为 `{"schema_version": 1, "unit": "<as_text>"}`。

每日调用方约定 `daily/<YYYY-MM-DD>/lesson/<subject_id>`、
`daily/<YYYY-MM-DD>/cards/<subject_id>` 和 `daily/<YYYY-MM-DD>/review`。
资料接入单元 `intake/<接入号>` 由 `ky intake land` 续做，通用 `landing resume` 只给提示（退出 2）。
这些约定不参与引擎判断。

## 2. 清单与目标协议

清单是 UTF-8 JSON（`ensure_ascii=False, sort_keys=True, indent=2`，末尾加换行）：

```json
{
  "schema_version": 1,
  "unit": "intake/example",
  "items": [{"target": {"kind": "file", "key": "staging", "name": "result.json"},
             "before": null, "after": {"sha256": "…", "bytes_b64": "…"}}]
}
```

每项必须有 `target` 映射、`before` 和 `after`；`target.kind` 必须在目标表内。同一单元不允许
完全相同的 `target` 映射。目标负责解释其余字段，并通过 `Target` 协议提供：

- `observe(item) -> Literal["before", "after", "other"]`：只读观察。
- `apply(item) -> None`：执行本项写入；让异常向上传播。
- `describe(item) -> str`：冲突报告用的一行摘要，不输出正文。

## 3. 引擎接口（`ky.unit_landing`）

- `prepare_unit(root, unit, items, targets) -> Path`：写临时清单、重读校验，再只写一次发布。
  已有清单解析后相同则返回原路径，不同则以 `ContractError("已有清单，请续做", path)` 拒绝。
- `resume_unit(root, unit, targets, *, dry_run=False) -> LandingResult`：有 `done.json` 则直接
  返回 `done=True` 和空结果，不读清单或目标。没有清单则报 `ContractError("没有清单", path)`。
  否则按清单顺序执行以下三态规则；非预演且全部确认到写后态后发布 `done.json`。
- `open_units(root) -> tuple[UnitKey, ...]`：只列有 `plan.json` 而没有 `done.json` 的单元，按
  `as_text()` 排序；根不存在则返回空元组。

| 观察到 | 处理 |
| --- | --- |
| `after` | 不写，记 `already`。 |
| `before` | 预演记 `pending`，不写；否则执行 `apply`，重查到 `after` 才记 `applied`。 |
| `other` 或写后未到 `after` | 抛 `LandingConflict`（`ContractError`），带目标摘要、所见状态与 `<plan 路径>.items[<i>]`。 |

`LandingResult(unit, outcomes, done)` 的 `outcomes` 是 `tuple[tuple[int, str], ...]`，每项为
零起算索引及结果。预演不会写入完成记录；已完成单元仍直接返回完成。冲突前已写项不回退，后项
不再访问；续做从第 0 项重新对照同一张清单。其他独立单元不受阻挡。

## 4. 文件目标与命令

`FileTarget(resolve)` 接受调用方提供的解析函数 `resolve(target) -> Path`，返回绝对路径。
`file_item(key, name, data: bytes, *, previous: bytes | None) -> dict` 构造清单项：

- `target = {"kind": "file", "key": "<注册表键>", "name": "<相对路径，可为空>"}`。
- `before` 为 `null`（文件不存在）或 `{"sha256": "<旧字节摘要>"}`。
- `after = {"sha256": "<新字节摘要>", "bytes_b64": "<新字节 base64>"}`。

观察只读一次目标字节，优先匹配新摘要，再匹配不存在或旧摘要。只有文件不存在视为无内容；
其他读取错误向上传播。新文件经临时文件重读比对后只写一次发布，替换使用 `replace_bytes`。

`workspace_targets(workspace) -> dict[str, Target]` 提供 `file`、`review_item` 两种工作区目标。

M14 `landing status --workspace <注册表>` 每行打印一个未完成单元，没有则不输出。
`landing resume <单元> --workspace <注册表> [--dry-run]` 使用 `state.unit_landings` 和内置
`file`、`review_item`（见 `state_sources.md`）目标，成功时各项打印 `索引: 状态`。文件目标先
确认注册表路径在工作区内，再确认文件路径解析后仍在键根内。契约错误报错退出 2；成功退出 0。

## 5. 不做的事

没有全局闸门、过期检查、跨进程锁、自动重试、自动清理清单、按节续做、单元依赖或删除复习项。
