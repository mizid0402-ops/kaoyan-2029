# M74 AI 起草

## 1. 用途与端口

把一次结构化起草打包，交给使用者选定的执行者，收回一个 JSON 对象。M74 在
`ky.ai_draft` 暴露以下端口；`accepted` 只表示可供预览，不表示批准。

| 端口 | 说明 |
|---|---|
| `prepare_pack(ws, *, pack_id, spec, payload) -> Pack` | 写任务包；`pack_id` 是一个目录名，`payload` 是输入映射 |
| `load_profiles(ws) -> Profiles` | 读取执行档；未登记时 `default=None, profiles={}` |
| `resolve_executor(ws, task_kind, *, override=None) -> Executor` | 按配置选出一个执行档或手填 |
| `run_pack(pack, executor, *, validate) -> DraftOutcome` | 核对现有回件，或执行并核对 |
| `collect_result(pack, *, validate) -> DraftOutcome` | 只核对最新尝试的回件，不写文件、不调用执行者 |

- `TaskSpec(kind, instructions, schema, example)`：任务种类、Markdown 说明、供执行者看的
  JSON Schema 和完整合法的合成示例。`Pack` 含 `path`、`pack_id`、`spec`、`payload`。
- `Executor` 含 `name`、`kind`、`processing`、`profile`、`unconfigured`。手填名和类型均为
  `manual`，`processing=local`，配置为空。`Profiles` 含 `default`、`profiles`。
- `Validate` 是调用方的纯函数 `Callable[[Mapping], list[Problem]]`，空列表即通过。
  `Problem(code, field, hint)` 的整体问题 `field` 为空；改法不含原文、锚、密钥。
- `DraftOutcome` 含 `status`（`awaiting_result`、`accepted` 或 `needs_action`）、
  `result`（仅通过时有对象）、`problems`（元组）、`attempts`（本包已记账的模型调用次数）、
  `executor`（执行档名）及 `reply_path`（本次 `result.json`）。缺回件时 `collect_result`
  返回 `awaiting_result`，手填可修改后反复收件，不计调用数。
- 业务拒绝为 `AiDraftProblems(ValueError)`，`problems` 是字符串元组。配置违约为 `ContractError`。

## 2. 配置与选择（D9–D12）

在 M0 注册表以 `settings.ai_draft_profiles` 登记 UTF-8 YAML，模板见
`examples/ai_draft_profiles.yaml`。未登记和已登记但读不了或写坏是不同情况。

| 键 | 规则 |
|---|---|
| `schema_version` | 整数 `1`，非布尔 |
| `default` | 可省；填写时必须是 `profiles` 中的名字 |
| `profiles` | 执行档映射，名字匹配 `^[a-z0-9][a-z0-9-]*$`，不用 `manual`、`default` |
| `type` | `command`、`openai_chat` 或 `anthropic_messages` |
| `processing` | 必填 `local` 或 `remote`，由使用者标明；本机命令也可能外发 |
| `timeout_seconds` | 必填正整数 |
| `argv` | 命令型必填非空字符串列表；占位符见 §4 |
| `base_url`、`model` | HTTP 必填非空字符串；URL 含版本前缀，去掉尾斜线后追加端点 |
| `api_key_env` | HTTP 可选；环境变量名，运行时不存在则报契约错误，不调用 |
| `max_tokens` | Anthropic 必填，OpenAI 兼容可选；填写值为正整数 |

未知键一律拒绝。不在 YAML 写密钥值，不接受 `api_key`。

在 M63 偏好里可写：

```yaml
ai_draft:
  tasks:
    example.points.v1:
      executor: default
      local_only: false
```

1. 有 `override` 优先：`manual` 表示手填，其他值是明确执行档名。
2. 否则看任务的偏好 `executor`（缺省 `default`）；`manual` 表示手填，`default`
   取执行档文件里的 `default`，其余值为执行档名。找不到指定的档则业务拒绝。
3. 未登记执行档或文件无 `default`，且没有指定档名时，走 `unconfigured=True` 的手填；
   调用方提示可以手填，也可以配置执行档。
4. `local_only: true` 对标为 `remote` 的选档作业务拒绝，包括通过 `override` 选出的档。
   开单时调用方总要展示档名和 `processing` 作为软提醒。

## 3. 磁盘布局与说明

在注册的 `staging` 下以 `ai_draft/<pack_id>/` 保存 `TASK.md`、`input.json`、
`output.schema.json`、`example.json`。四个文件可按同号重写；不重写 `attempts/` 或调用账。
顶层 `TASK.md` 默认指向 `attempts/01/result.json`；实际收件以 `DraftOutcome.reply_path` 为准。

每次尝试在 `attempts/NN/` 保存同样四个文件及执行者返回的 `result.json`。
校验拒绝的回件保留原名；确认传输失败时，已有的 `result.json` 改名为 `result.failed.json`，
不作为回件收取。传输失败的那次尝试就此结束：之后才出现在该目录的文件（例如包装脚本留下的进程迟交）也不收，
收件结果仍是那次的失败码；改走手填时另开下一个尝试目录，不记模型调用。
校验拒绝后再调用时，新尝试附 `error.json`，内容是问题对象列表（`code`、`field`、`hint`）。
`status.json` 是模型调用账，内容为 `[{n, executor, outcome, code}]`，不保存提示词、输入、
回复、请求头或命令输出；一个调用在开始前记为 `running`，完成后更新状态和首个问题码
（无问题为 `null`）。没收到确切回件（传输失败、启动配置错误）记为 `failed`，与回件被校验拒绝的
`needs_action` 分开；只有 `failed` 关闭该次尝试，调用方的问题码不影响这一判断。已落盘的调用即占用次数，包含中断和超时。手填没有调用账条目。

模板共五段：调用方的任务说明原样插入；输入、输出格式和示例；只交一个 JSON 对象，做不了写
`{"stop": "原因"}`；有上次问题时据 `hint` 修改；最后给出交件方式。文件型引用本地文件，
并给出本次 `result.json` 的绝对路径，只许写这一文件，不改其他文件、不运行其他命令。
对话型内嵌输入、Schema、示例和上次问题，要求直接回复 JSON 对象。

## 4. 执行、核对与重试（D13）

- 手填：建或复用最新尝试，返回 `awaiting_result` 和交件路径。
- OpenAI 兼容：`POST /chat/completions`，如需鉴权用 Bearer 头。请求含 `model`、
  两条 `messages`（system 为任务说明、user 为对话型材料）、可选 `max_tokens`。
  取 `choices[0].message.content`；空字符串为 `no_result`，`finish_reason: length` 是 `truncated`。
- Anthropic：`POST /messages`，用 `anthropic-version: 2023-06-01`，如需鉴权用 `x-api-key`。
  请求含 `model`、`max_tokens`、顶层 `system` 和一条 user 消息。依序拼接 `text` 块，
  无文本为 `no_result`；`stop_reason: max_tokens` 是 `truncated`。
- 命令：逐项替换 `argv` 占位符，不拼 shell；`.py` 由 `sys.executable -X utf8` 启动。
  `{task_dir}`、`{task_file}`、`{reply_file}`、`{error_file}` 分别是本次尝试目录及其下
  `TASK.md`、`result.json`、`error.json` 的绝对路径。没有纠错信息时 `{error_file}` 对应路径没有文件。
  工作目录是本次尝试目录，关闭标准输入并丢弃标准输出及错误。超时杀整个进程树；
  非零退出为 `exit_<码>`，退出零但未交件为 `no_result`，启动配置错误为契约错误。

HTTP 回复文本原样保存后和手填、命令走同一套核对。读取 UTF-8，去首尾空白，只剥一层首末行
的 Markdown 代码围栏，再解 JSON；失败报 `not_json`，非对象报 `not_object`。恰好只有一个
字符串 `stop` 字段时报 `stopped`，以原因前 200 字为 `hint`。其他对象交 `validate`。

再次运行先核对最新现有回件，已通过或明确停止则返回；若调用账的最后一条是同次尝试且仍为
`running`，`run_pack` 返回前更新该条，`collect_result` 不写调用账。每包最多记两次模型调用；
拿到确切回件但未通过时，可带问题立即重试一次；明确停止不重试。传输失败不自动重试：
非 2xx（含重定向）报 `http_<状态码>`，超时、连接失败分别报 `timeout`、`connection`，
缺回件和截断等见执行者规则。超时可能已计费。使用者选择再次运行时仍受同一份调用账限制，
达到上限且没有可用回件时返回 `attempts_exhausted`；最后一次是 `failed` 时提示改为手填（另开新路径），
否则提示原地修正回件。

## 5. CLI 与边界

`py -3.12 -m ky ai-draft show [--task KIND] [--workspace REG]` 只展示文件路径、默认档、
各档的类型和是否外发、HTTP 密钥环境变量的设置状态（不展示值）。指定任务时展示选档结果
或拒绝理由；不发请求。退出码：0 成功，1 业务拒绝，2 契约错误，3 用法错误。

不实现 Schema 引擎，不迁移 M47 / M72，不推断执行档是否真的不外发，不自动重发传输失败，
不跨档兜底，也不借用 `daily_ai_command`。教材细化和批准流程不属于 M74。
