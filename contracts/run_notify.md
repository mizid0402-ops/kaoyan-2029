# M52 运行通知

用户决定（2026-11-12）：无人值守的任务需要人处理时，必须主动告诉用户，而不是只留在日志里；先用本机 Windows 通知作示例渠道，
`failed` 第一次出现就通知。M52 只做三件事：**去重、调用用户登记的通知脚本、记账**。它不知道 M47 的状态含义——
"哪些状态要通知"由调用方决定，所以以后别的无人值守任务可以直接复用。

实现 `ky/run_notify/`（`port.py`、`store.py`）。依赖方向：M47 的 CLI 调用 M52；M52 **不 import `ky.daily_run`**，
运行脚本的函数由调用方传入。不 import 任何 `_` 开头的私有名；不写死科目 ID、年份、学校。

## 公开端口

```
Notice(source: str, day: date, status: str, reason: str, log_file: Path | None)   # 冻结数据类
send_notice(workspace, notice, *, run_script, now=None) -> str
```

返回值是固定编码：

| 返回值 | 含义 |
|---|---|
| `not_registered` | 没登记 `settings.notify_script`；什么都不做 |
| `duplicate` | 当天已为同一条通知单送达过；不调用脚本 |
| `sent` | 脚本退出码为 0，已记账 |
| `failed_exit` | 脚本退出码非 0；不记账 |
| `failed_timeout` | 脚本超时；不记账 |

- **参数先校验再运算**：`workspace` 是 `Workspace`；`notice` 是 `Notice`；`source`、`status`、`reason` 是非空、单行
  （`len(value.splitlines()) == 1`）、长度 ≤ 200 的字符串；`day` 是 `date`（`datetime` 不算）；`log_file` 是 `Path` 或 `None`；
  `now` 是带时区的 `datetime` 或 `None`；`run_script` 可调用。否则 `ContractError`，路径写参数名。
- `run_script(script: Path, args: Sequence[str], timeout_seconds: float) -> int | None`：返回退出码，超时返回 `None`。
  M52 只看"是否等于 0"。超时 60 秒（模块常量 `SCRIPT_TIMEOUT_SECONDS`：通知脚本不该慢，不能拖住每小时一次的运行）。
- `now` 只用于记账的 `at` 字段；缺省取本机时区的当前时间。

**顺序**：

1. 读 `workspace.notify_script`；为 `None` → `not_registered`，**不建目录、不写任何文件**。
2. 读当天记账文件（**只读一次**）；已有同一个去重键 → `duplicate`，不调用脚本。
3. `workspace.require("settings.notify_script")`：登记了但文件缺失 → `ContractError`，由调用方处理。
4. 调用 `run_script`。
5. 退出码为 0 → 记账并返回 `sent`；否则返回 `failed_exit` / `failed_timeout`，**不记账**（下一次触发会再试；
   脚本一直失败的代价只是每次触发多跑一个最长 60 秒的脚本）。

**去重键**：`(source, status, reason)` 三个字符串原样比较，按 `day` 分文件。先调用后记账：两步之间进程被杀只会多通知一次，
不会漏通知。

## 脚本约定（与 `settings.daily_ai_command` 的写法平行）

```
<script> --source <source> --date <YYYY-MM-DD> --status <status> --reason <reason> [--log-file <path>]
```

- 脚本只负责把这几项展示给用户，显示什么文字由脚本决定。退出码 0 表示已送达。M52 不读它的 stdout / stderr。
- `log_file` 为 `None` 时不带 `--log-file`。
- 脚本按扩展名执行（`.py`、`.cmd`、`.bat`、`.ps1`），由调用方传入的 `run_script` 负责；示例见 `tools/daily_notify.example.ps1`。
- 注册表键 `settings.notify_script`（M0）：路径(F)、可选，主注册表与本地补充注册表都允许（`contracts/workspace.md`
  §2.1、§2.6）。"未登记"读属性是否为 `None`，不按错误文字。
- **参数里不含完整 URL**，由调用方保证：M47 的 CLI 把 `reason` 归一化为 `redacted_tail(" ".join(text.split())[:200])`
  （所有空白压成单个空格，取前 200 字符，再把 URL 换成 `<url>`；结果为空时用状态名）。

## 记账文件

`staging/run_notify/<D>.json`（已登记写入根 `staging` 下，目录按需创建），用 `ky.file_io.atomic.replace_bytes` 原子写：

```json
{"schema_version": 1, "date": "2026-11-12",
 "sent": [{"source": "daily-run", "status": "needs_user", "reason": "release_declined",
           "at": "2026-11-12T07:19:03+08:00"}]}
```

- 不是"只写一次"的文件，所以不用 `os.link`。
- 文件存在但不是合法 JSON 或形状不对 → `ContractError` 带路径（fail-closed）。

## 已知并接受的行为

- 同一天原因从 A 变 B 再变回 A，第二次 A 不通知（去重键按天、按原文）。
- 调用方传入的原因里带随机临时文件名时，同一问题每次触发文本不同，会重复通知（问题确实还在，一天最多十几条）。
- 记账文件写失败时脚本其实已送达，调用方会把它当作失败处理，之后每次触发重发，直到能写为止。

## 不做的事

- 不判断哪些状态要通知（调用方的事）；不做"恢复正常"通知；不读脚本的输出；不提供需要账号、口令或第三方服务的渠道
  （示例脚本只做本机通知）；不替用户登记注册表键。
- 不提供查询接口：区分失败原因只靠返回值。

## 最小验收命令

```
py -3.12 -m unittest tests.contract.test_run_notify tests.contract.test_daily_run tests.contract.test_workspace
py -3.12 -c "import ky.run_notify, ky.__main__"
```
