# M48 教材文字

用户决定：**扫描教材必须先由程序转成文字再交给 AI（AI 接口不收 PDF）；只按需识别、不整本识别；教材文字是受版权材料的
衍生物，只放 `staging/`，绝不进 git；OCR 引擎可替换，默认 RapidOCR 且是可选依赖。** M48 做三件事：
**定位**（书签目录、文字层搜索，不需要 OCR）、**取页文字**（有文字层直接抽，没有才 OCR）、**逐页缓存**（可续做）。

实现 `ky/textbook_text/`；CLI 为 `ky textbook-text <命令> [--workspace REG]`。只经公开端口：`ky.ledger.load_ledger`、
`ky.workspace`（`require`、`write_target`）、`ky.file_io.atomic.replace_bytes`、`ky.models.ContractError`、
`filelock.FileLock`、`pypdf`。不 import 任何 `_` 开头的私有名；不写死科目 ID、年份、学校、资源 id。**不改 M36、M45、M47。**
调用方（例如 M47 的 AI 包装脚本）只依赖本文的公开面。

页序口径（全模块统一）：**PDF 实际页序，1 起，闭区间**。页数一律是 `len(pypdf.PdfReader(path).pages)`（与 M36 同源）。
书签目标页 `get_destination_page_number` 是 0 起，本模块返回前加 1。

## 公开端口

```python
read_pages(workspace, resource_id, first, last, *, engine=None, renderer=None,
           max_seconds=None, refresh=False, clock=time.monotonic) -> PageResult
read_page_ranges(workspace, resource_id, ranges, *, engine=None, renderer=None,
                 max_seconds=None, refresh=False, clock=time.monotonic) -> PageResult
cached_pages(workspace, resource_id, ranges) -> PageResult
outline_entries(workspace, resource_id) -> tuple[OutlineEntry, ...]
search_pages(workspace, resource_id, phrases, *, limit=20) -> dict[str, tuple[int, ...]]
seed_ranges(input_package) -> SeedPlan
format_pages(pages) -> str
pages_cover(citations, done_pages) -> tuple[str, ...]
```

- `read_page_ranges` 的 `ranges` 是 `[(first, last), ...]`，页按**给出的顺序**处理（决定超限时谁被截掉）；`read_pages` 是单区间写法。
- `engine`、`renderer`、`clock` 是替换与测试接缝，生产不传：`engine` 实现 `OcrEngine`，`renderer(path, page) -> image` 默认
  pypdfium2，`clock` 默认 `time.monotonic`。
- `cached_pages` 只返回已缓存且有效的页，**不抽取、不识别、不取锁**；缓存损坏的页同样记 `cache_corrupt:<页号>` 警告并算缺页。

数据类型（冻结 dataclass，`ky.textbook_text` 导出）：

```python
PageText(resource_id, page, method, text, confidence, engine)   # method: "text_layer" | "ocr"
PageFailure(page, reason, detail="")      # reason: over_limit | ocr_failed | text_layer_failed | cache_write_failed
PageResult(pages, missing, failures, warnings)
OutlineEntry(title, page, depth)          # page 1 起，depth 从 0 起
SeedRange(first, last, coarse)            # NamedTuple
SeedPlan(ranges, skipped, truncated, subject_resources)
```

- `PageResult.pages`：已完成的页，按页序；`missing`：未完成的页（时间预算到点、超出页数上限、失败），按页序；
  `failures`：失败页与原因（含 `over_limit`），页号 ⊆ `missing`，`detail` 只是异常类型名，**不含教材原文**；
  `warnings`：不影响完成的提示（目前只有 `cache_corrupt:<页号>`）。
- 文字层页的 `confidence`、`engine` 为 `None`；OCR 页的 `confidence` 是各行置信度的平均（没有识别出任何行则为 `None`），
  `engine` 是引擎名（默认 `rapidocr-onnxruntime <版本>`）。

## 参数与资源解析（先校验，再运算）

所有公开函数**先校验参数**，不合规一律是带资源 id 的 `ContractError`（实际类型 `TextbookTextError`，见"错误"），**不是 `TypeError`**：

- `resource_id` 字符集 `[A-Za-z0-9._-]{1,80}`，**且不以 `.` 开头或结尾**（它会变成缓存目录名；`..` 与 `.lock` 因此不可能是目录）；
- `first`、`last` 是整数（`bool` 不算），`1 <= first <= last <= page_count`；`ranges` 非空；
- `max_seconds` 为 `None` 或有限正数；`search_pages` 的 `phrases` 是非空文本列表（规整后不为空白）、`limit` 是正整数。

资源解析的**错误优先级固定**，每一步有稳定的 `code`（调用方与测试按 `code` 区分，不看错误文字）：

1. 台账里找不到 `resource_id` → `not_found`；
2. 找到但 `may_be_structured()` 为假（非本地文件、版权不允许、已撤回）→ `not_usable`；
3. 路径解析后越出工作区 → `outside_workspace`；文件不存在 → `file_missing`；后缀不是 `.pdf` 或 pypdf 读不开 → `not_pdf`。

台账过滤**不取 `material_kind` 限制**（M36 的目录另外只取教材类、笔记类、AI 生成类；本模块只要求能被结构化）。台账读取用
`workspace.subjects` 加 `LEDGER_SUBJECT_CATEGORIES` 作为允许的科目集，原因同 M36：行里出现其他科目 id 会让整份台账无效。
`LedgerError` 转成 `ContractError("reference.ledger")`。本模块**不重新哈希 PDF**：台账的 `sha256` 只进缓存键。

## 取页文字：三档文字层判定

逐页判定"有没有文字层"：

1. pypdf 抽出的文字 `strip()` 后字符数 `>= TEXT_LAYER_MIN_CHARS`（初值 30），且乱码字符（U+FFFD、私用区字符）占比
   `<= GARBLED_RATIO_MAX`（初值 0.2）→ **文字层**；
2. 字符数 `< TEXT_LAYER_MIN_CHARS` 且该页**没有图像**（`page.images` 为空）→ **文字层**，文字可以为空——空白页、只有章标题的
   原生电子页**不触发 OCR，也不要求引擎已安装**；
3. 其余 → **OCR**（渲染比例 `RENDER_SCALE = 2.0`）。

已知局限：扫描软件自带的低质量隐藏文字层（字符多、错字多）会被第 1 档直接采用；缺 ToUnicode 的字体抽出乱码，只靠乱码占比
挡一部分；**"页上有图"不等于没有文字层**（扫描图加隐藏文字层很常见），所以有图的页只有在同时字很少时才走 OCR。
文字层里的孤立代理字符一律换成 U+FFFD（否则写不成 UTF-8，且同属"乱码"信号）。

OCR 输出各行用 `\n` 连接，**不去页眉页脚、不修标点、不删任何识别出的文字**；空白页的 OCR 结果也缓存。

**引擎未安装**：只有范围内**确有需要 OCR 且缓存里没有的页**时才检查；检查在开始识别任何页之前，抛 `code=ocr_unavailable` 的
`TextbookTextError`，消息写明哪些页需要 OCR 与安装方法（`pip install rapidocr-onnxruntime pypdfium2`），不是 `ImportError`。
第 2 档页与缓存命中的页不需要引擎。库是可选依赖（`pyproject.toml` 的 `ocr` 额外依赖），延迟导入。

**时间预算** `max_seconds`：从调用开始计时（**含等锁**），到点后**不再开始新页**（正在做的那页做完），其余页进 `missing`
（不记 `failures`）。**读缓存不看时间**：预算被等锁用完时，已缓存的页照常返回；到点后也不再去加载 OCR 引擎（因此此时即使库没装也
不报 `ocr_unavailable`，需要识别的页只是进 `missing`）。**单页失败**（引擎或渲染抛异常、该页文字层读不出、缓存写失败）：该页不写缓存、记 `failures` 且进
`missing`、继续下一页。进程被杀时已完成的页已落盘，再次运行从缺的页续做。

**页数上限** `MAX_PAGES_PER_CALL`（初值 40）：一次调用最多**抽取或识别**这么多页，**缓存命中的页不计入**（请求 50 页、其中 45 页
已缓存，只处理其余 5 页）；**需要处理而超出的页（按给出的顺序靠后的）不报契约错误**，进 `missing` 并在 `failures` 记
`over_limit`，调用方可分批续做。

## 缓存与过期

- 目录 `write_target("staging") / "textbook_text" / <resource_id>`；写入前 `mkdir(parents=True, exist_ok=True)`；**不新增注册表键**。
  路径包含检查两步：`textbook_text` 解析后在 `staging` 内，`<resource_id>` 解析后在 `textbook_text` 内。
- 每页一个 JSON `page-0050.json`（页号 4 位补零）：`{schema_version, resource_id, page, method, text, confidence, engine,
  source_key}`，UTF-8、`ensure_ascii=False`，用 `replace_bytes` 原子写，写后不重读。**文字层页同样缓存**（`show` 靠它）。
- `source_key = "<台账 sha256>-<st_size>-<st_mtime_ns>"`（一次 `stat`，不重新哈希）。读缓存时不一致 → 过期，重新识别并覆盖。
  代价：文件从备份恢复使 mtime 变化会重新识别，可接受。
- 引擎名不同**不**自动重做（避免升级库后整本重识别）；`refresh=True`（CLI `--refresh`）才重做。
- 缓存文件损坏（不是合法 UTF-8 JSON、缺字段或类型不对、`resource_id` 或 `page` 与文件不符、`schema_version` 不认识）：**不静默吞**
  ——重新识别并覆盖，`warnings` 记 `cache_corrupt:<页号>`；这是警告，**不进 `failures` / `missing`、不影响退出码**。
- 并发：`staging/textbook_text/.lock` 取 `filelock.FileLock`（硬锁，进程退出由系统释放，不用 `SoftFileLock`），**最多等待
  `LOCK_WAIT_SECONDS`（初值 300）**，超时抛 `LockTimeoutError`（CLI 退出 3）。**锁等待计入 `max_seconds`**：等锁上限
  `min(LOCK_WAIT_SECONDS, max_seconds − 已用时间)`（不小于 0）；`max_seconds` 为 `None` 时等锁上限就是 `LOCK_WAIT_SECONDS`。
  只读的 `cached_pages` 与定位函数不取锁。

## 定位教材页

阶段项的页码是粗指针，所以本模块提供定位依据，由调用方决定页区间。两个函数都**只读、不写缓存**；**不能定位的书（扫描且无可用
书签）两个函数都返回空，调用方必须把"无法定位"当作正常情形**。

- `outline_entries`：读 PDF 书签（`reader.outline` 递归展开，页码加 1），按文档顺序返回 `OutlineEntry`。**过滤掉标题是纯数字、
  `page N`、`第 N 页` 的页码式书签，以及指向页外或无法解析页的书签**；过滤后剩余条数 `< 总条数 × OUTLINE_USABLE_RATIO`
  （初值 0.5）→ 整本当作"没有可用书签"，返回空元组。书签树读不出也返回空。
- `search_pages`：**只搜有文字层的页**（判定同上，不 OCR；读不出的页与扫描页一样不参与）；`phrases` 一次传多个，**全书只扫一遍**；
  匹配前把页文字里**中文字符之间的换行与空白去掉**（`normalize_for_search`，PDF 文字层常把中文词在行内截断），短语同样规整；
  返回 `{短语: 页号升序, 最多 limit 个}`，没命中的短语对应空元组；所有短语都已达上限时提前结束。

## 种子页区间

`seed_ranges(input_package) -> SeedPlan`：输入是调用方**已读入**的 M36 输入包 dict（`{"context": {"stage_items", "materials",
...}}`），**不读文件、不接收 workspace**；页数取自 `context.materials[*].page_count`（同一份快照）。

- 每个科目取 `context.stage_items` 中 `remaining_quantity > 0` 的项（**按阶段项原有顺序**）的 `pages` 型 `citations`；只处理
  `format == "pdf"` 的材料；`quote` 型引用与文本类材料忽略；引用的资源不在 `context.materials` 里 → 记入 `skipped`。
- **每段两端先各加 `PAGE_MARGIN`（初值 3）并夹到 `[1, page_count]`，再把相邻或重叠的段合并**；不连续的保持多段（顺序按首次出现）。
- **`coarse` 按段标记**：同一 `(resource_id, start, end)` 被该科 `>= COARSE_SHARE_MIN`（初值 3）个剩余阶段项共用（一个项引用两次
  只算一次）→ 该段 `coarse = True`（只是章首指针）；合并段只有每个组成段都 coarse 才 coarse。
- **种子页上限按科目计** `SEED_PAGES_PER_SUBJECT`（初值 15）：每科内部按顺序累计页数，达到上限时把当前段截到上限为止（段内保留靠前
  的页，截掉的部分记入 `truncated`），后面的段整体进 `truncated`。因此**每科至少保留第一段的前 N 页**；不丢弃信息，不报错；
  科目之间互不挤占。
- **起点超出 PDF 页数的引用区间**（阶段项的页码已过期）不让整个计划失败：这一段不进 `ranges`，以引用原样 `(resource_id, start, end)`
  记入 `truncated`（排在该科因上限被截掉的项之后），其余段照常。终点超出页数只是夹到最后一页。
- 结果：`ranges: {resource_id: (SeedRange, ...)}`；`skipped: (resource_id, ...)`；`truncated: ((resource_id, first, last), ...)`；
  `subject_resources: {subject_id: (resource_id, ...)}`（该科保留下来的种子段所属资源，按出现顺序，供调用方按科目分配识别预算）。
  若两个科目引用同一资源，该资源的段按科目顺序依次列出，不再跨科目合并。
- 输入包形状不对（不是对象、缺 `context`、`stage_items` 不是列表、引用区间非法）→ `code=bad_input` 的契约错误。
  没有任何 `pages` 型引用不是错误，返回空计划。

## 格式化与引用核对

- `format_pages(pages)`：每页一块，块首固定一行页头 `=== <resource_id> PDF 第 N 页（引用用此页序，不是书内印刷页码）===`，后接
  正文；块之间空一行。
- `pages_cover(citations, done_pages)`：`citations` 是 bundle 任务里的 `[{resource_id, locator}]`；`done_pages` 是
  `{resource_id: set(页)}`。`pages` 型区间必须**整段**落在 `done_pages[resource_id]` 内；返回未被覆盖的引用描述
  （`"<resource_id> PDF 第 a-b 页"`，单页写 `第 a 页`，重复的合并，保持首次出现的顺序）；空 = 全部覆盖。
  `quote` 型引用忽略；`pages` 型引用的资源不在 `done_pages` 里，**按页集为空处理（视为未覆盖）**——模型引用一本没读过的书的页码
  不能放行。引用形状不对 → `bad_input` 契约错误。

## CLI 与退出码

`py -3.12 -m ky textbook-text <命令> [--workspace P]`，成功时 stdout 一行 JSON（`show` 除外）：

| 命令 | 输出 |
|---|---|
| `outline --resource R` | `{resource_id, entries: [{title, page, depth}]}`（过滤后） |
| `search --resource R --phrase 词 [--phrase 词 ...] [--limit N]` | `{resource_id, matches: {短语: [页号]}}` |
| `seed --from-input FILE` | `{ranges: {资源: [[first, last, coarse]]}, skipped, truncated, subject_resources}`；CLI 读一次输入包文件（不需要工作区注册表）；没有任何 `pages` 引用时仍输出一行，`ranges` 为空对象 |
| `ensure --resource R --pages A-B [--pages C-D ...] [--max-seconds N] [--refresh]` | `{resource_id, requested: ["A-B"], done, missing, failures: [{page, reason, detail}], warnings, ocr_pages, text_layer_pages, seconds}`；`--pages` 也接受单页 `N` |
| `show --resource R --pages A-B` | 按 `format_pages` 打印**已缓存**页（不触发识别、不取锁）；缺页列在 stderr |

退出码：`0` 全部完成（`warnings` 不影响）；`4` 有 `missing`（含失败页、超限页、`show` 缺页，可再次运行续做）；`2` 契约错误（含参数错、
用法错、引擎未安装）；`3` 锁等待超时。

错误信息走 stderr，M48 自己的错误只含资源 id、页号与问题类型，**不含教材正文与绝对路径**；工作区注册表与台账自己的契约错误原样转出。
`ensure` 的 `done` 包含缓存命中的页；`ocr_pages` 是 `done` 里 `method == "ocr"` 的页。

## 错误

M48 的契约错误都是 `ky.models.ContractError` 的子类 `TextbookTextError`，`path` 是资源 id（没有资源时是参数名），`code` 取值：
`bad_argument`、`not_found`、`not_usable`、`outside_workspace`、`file_missing`、`not_pdf`、`ocr_unavailable`、`bad_input`、
`lock_timeout`（`LockTimeoutError`）。调用方按 `code` 或类型区分，不按消息文字判断。

## 不做的事

- 整本预识别；空闲时提前识别后续几天的页（`ensure --lookahead`）。
- 目录页索引（把扫描书的目录页 OCR 成"标题到页码"表）：书签是页码式的扫描书、扫描且无书签的书目前只能靠种子页兜底。
- 表格、公式、图的版面还原；OCR 质量自动评分与人工校对界面（只记录平均置信度）。
- 非 PDF 材料；网页类 `remote_reference`。
- 给 AI 包装脚本的规则（选页、预算分配、停摆规则）不在本模块；它们属于包装脚本，只依赖上面的公开面。
- 不改 M36 的输入包与引用校验，不改 M45、M47。

## 最小验收命令

```
py -3.12 -m unittest tests.contract.test_textbook_text tests.contract.test_workspace
py -3.12 -c "import ky.__main__"
```

测试全部用合成 PDF 与替身 OCR 引擎，不读 `data/personal/`、不依赖真实 OCR 库；真实 RapidOCR 的集成测试默认跳过，
设置环境变量 `KY_TEXTBOOK_OCR_INTEGRATION=1` 才运行。
