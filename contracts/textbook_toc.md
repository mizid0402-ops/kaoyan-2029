# M49 教材目录索引

> 修订 2026-11-09（M49-B）：解析规则兼容"第N节 + 标题点线页码同行 + 括号页码子行"版式（见「解析规则」）；其余不变。
> 修订 2026-11-09（M49-C）：目录页在 PDF 里乱序时，解析前按页键稳定重排（见「解析规则」"目录页乱序"）；不乱序的输入不变。

用户决定：**书签是页码式的扫描书、扫描且无书签的书，也要能定位到章节页**；教材文字是受版权材料的衍生物，只放 `staging/`，
绝不进 git；解析目录由**程序**做，不让 AI 参与。M49 做三件事：**找到目录页并取文字**（经 M48，扫描页自动 OCR 并缓存）、
**把目录文字解析成条目**（节号、标题、印刷页码）、**确定"印刷页码 → PDF 页序"的偏移并抽样核对**，通过才把索引标为可用。

实现 `ky/textbook_toc/`；CLI 为 `ky textbook-toc <命令> [--workspace REG]`。只经公开端口：`ky.textbook_text.read_pages` /
`OutlineEntry` 及其结果类型（M48）、`ky.ledger.load_ledger`、`ky.workspace`（`require`、`write_target`）、
`ky.file_io.atomic.replace_bytes`、`ky.models.ContractError`、`filelock.FileLock`、`pypdf`。不 import 任何 `_` 开头的私有名；
不写死科目 ID、年份、学校、资源 id。**不改 M36、M45、M47、M48。**

页序口径与 M48 相同：**PDF 实际页序，1 起，闭区间**；"印刷页码"指书页上印的号码。偏移 `offset = PDF 页序 − 印刷页码`。

## 公开端口

```python
build_toc(workspace, resource_id, *, toc_pages=None, offset=None, source=None,
          max_seconds=None, clock=time.monotonic) -> TocBuildResult
read_toc(workspace, resource_id) -> TocIndex | None
toc_entries(workspace, resource_id) -> tuple[OutlineEntry, ...]
entry_range(entries, index, page_count) -> tuple[int, int]
parse_toc(page_texts) -> ParseResult          # 纯函数，供测试与排查
```

- `toc_pages` 为 `None`（自动找）或 `(first, last)`（PDF 页序）；`offset` 为 `None`（自动估计）或整数；`source` 与 `clock` 是
  替换与测试接缝，生产不传：`source(first, last, max_seconds) -> PageResult` 取一个连续区间的页文字，默认包装 M48 的
  `read_pages` 并传**剩余秒数**；`clock` 默认 `time.monotonic`。
- `read_toc`：索引文件不存在 → `None`；`source_key` 与当前 PDF 不一致（过期）→ `None`；文件损坏 → 契约错误。
- `toc_entries`：只返回 `verified` 的索引的条目（形状与 M48 `outline_entries` 一致：`OutlineEntry(title, page, depth)`，
  `page` 已是 PDF 页序）；没有索引、过期或未通过核对 → 空元组；索引文件损坏 → 契约错误（抛出，不吞）。
- `entry_range(entries, index, page_count)`：第 `index` 条覆盖的 PDF 页区间 `(first, last)`。起点 = 本条的页；终点 = 之后
  第一个**深度不大于本条**的条目的页（同页允许，即区间可以只有一页）；没有这样的条目（最后一章 / 最后一节）→ 终点取
  `page_count`。选章因此覆盖整章，而不是章首一页。调用方仍受 M48 `MAX_PAGES_PER_CALL` 约束。`entries` 是序列，
  `index` 是 `0 <= index < len(entries)` 的整数（`bool` 不算），`page_count` 是正整数，否则 `code=bad_argument`
  （`path` 为参数名 `entries` / `index` / `page_count`）。

数据类型（冻结 dataclass，`ky.textbook_toc` 导出）：

```python
TocIndex(resource_id, source_key, toc_pages, offset, entries, printed_pages, verified, checks,
         unresolved, dropped, built_at)
TocBuildResult(index, status, notes)       # status: "verified" | "unverified" | "no_toc" | "incomplete"
ParsedEntry(number, title, printed_page, depth)
ParseIssue(number, title, printed_page, reason)
ParseResult(entries, unresolved, dropped)
Check(title, page, similarity, passed)
```

- `TocIndex.entries` 的 `title` 是**节号与标题合成的文字**（`"1.1 标题"`、`"第二章 标题"`；`习题` 一类无节号条目只有标题）：
  同名的"习题""小结"在每章都有，不带节号选页时分不清；`printed_pages` 与 `entries` 等长、同序。
- `offset` 为 `None`（没有任何偏移通过抽样）时，**`entries` 与 `printed_pages` 为空**：没有通过核对的偏移就给不出 PDF 页。
- `TocBuildResult.index` 只在 `verified` 与 `unverified` 时有值；`no_toc` 与 `incomplete` **不写索引**，`index` 为 `None`。
- `notes` 是给人看的原因串，取值见各节（`no_anchor`、`margin_too_small`、`page_unreadable:<页>:<原因>` 等）。

## 参数校验与错误优先级（先校验，再运算）

所有公开函数**先校验参数**，不合规一律是带资源 id 的 `TextbookTocError`（`ContractError` 的子类，带稳定的 `code`），
**不是 `TypeError`**：

- `resource_id` 字符集 `[A-Za-z0-9._-]{1,80}`，**且不以 `.` 开头或结尾**（它是索引文件名；`.lock` 因此不可能是索引名）；
- `toc_pages` 是 `None` 或两个整数（`bool` 不算），`1 <= first <= last`，页数 `<= TOC_PAGES_MAX`（初值 20）；
  `last <= page_count` 在解析出资源之后检查；
- `offset` 是 `None` 或整数（`bool` 不算），`-OFFSET_LIMIT <= offset <= OFFSET_LIMIT`（初值 60）；
- `max_seconds` 为 `None` 或有限正数；`source` 为 `None` 或可调用对象。

资源解析的**错误优先级与 M48 相同**，每一步有稳定的 `code`（调用方与测试按 `code` 区分，不看错误文字）：

1. 台账里找不到 `resource_id` → `not_found`；
2. 找到但 `may_be_structured()` 为假 → `not_usable`；
3. 路径越出工作区 → `outside_workspace`；文件不存在 → `file_missing`；后缀不是 `.pdf` 或 pypdf 读不开 → `not_pdf`。

参数错误排在资源错误之前（没有资源也先报参数错误）。`code` 取值：`bad_argument`、`not_found`、`not_usable`、
`outside_workspace`、`file_missing`、`not_pdf`、`index_corrupt`、`write_failed`、`lock_timeout`（`LockTimeoutError`）。
消息只含资源 id、页号与问题类型，**不含教材正文与绝对路径**。M48 的错误（例如 `ocr_unavailable`）原样向上抛。

M48 没有公开资源解析接口，所以 M49 按同一规则自己解析台账行并取 `source_key`（`<台账 sha256>-<st_size>-<st_mtime_ns>`，
一次 `stat`，不重新哈希）与页数（`len(pypdf.PdfReader(path).pages)`）。**记录**：以后建议由 M48 提供公开的资源信息接口，
取代这份重复实现（要改 M48，由决策者定）。

## 找目录页

- 给了 `toc_pages` → 直接取这个区间的文字（一次调用）。
- 没给 → **自动找**：从第 1 页起**逐页**取文字（只识别需要的页，已缓存的页 M48 不重复识别），最多看前
  `AUTO_SCAN_PAGES`（初值 24）页，逐页判断"像目录"：**有一整行**等于"目录"/"目 录"/"CONTENTS"（规整空白后，大小写不敏感；
  **不做子串匹配**，正文和前言里常有"文件目录"之类的词）**或**该页单独解析出的条目数 `>= TOC_MIN_ENTRIES_PER_PAGE`
  （初值 6）。目录页 = 从第一个"像目录"的页开始，到**连续两页都不像目录**为止（中间夹一页不像的保留，末尾那两页不算）；
  目录页数到 `TOC_PAGES_MAX` 也停。读不出的页（持续失败）按"空文本、不像目录"处理，并写进 `notes`；**但索引不得因此标
  `verified`**（见"`verified` 的最终条件"）：给了 `toc_pages` 时，范围内读不出的页都算；自动找时，找到第一个目录页之后扫描看过的
  读不出的页都算（包括用来判定目录结束的那两页，其中可能就有被截掉的目录页）；第一个目录页之前的前言页读不出不算。
- 找不到任何像目录的页 → `status = "no_toc"`，不写索引，`notes` 含 `scanned_pages:1-N`。
- 扫描途中还有页没取到（预算到点、M48 返回缺页且不是持续失败）→ `status = "incomplete"`，不写索引，已识别的页留在 M48 缓存里，
  再次运行从缓存续做。

## 解析规则（`parse_toc`，纯函数，输入各目录页文字，输出条目与未解析项）

先规整：`\r\n` 与 `\r` → `\n`，去掉每行首尾空白，丢掉空行；**不合并中文之间的换行**（解析靠"行的类型"）。OCR 常把一条目录拆成
多行：节号行、标题行、页码行；有的节号与标题粘在一行，有的页码没识别出来，页码前的点号数不定。

行分七类（正则在 `parse.py` 的模块常量里，带注释）。**目录标题行**（整行等于"目录"/"目 录"/"CONTENTS"，规整空白、不分大小写）
先剔除，它既不是条目也不进 `dropped`。其余按下面**从上到下**的顺序判断，第一个命中的类别生效：

1. **页码行**：只含点号 / 省略号 / 中点 / 项目符号（`•`）/ 空白和**一个** 1–4 位阿拉伯数字（`..42`、`.13`、`407`、目录页自己的
   页码 `·3·`）；`1.1` 这样有两组数字的不是页码行。**数字两侧都带点号 / 中点**（`·3·`）的是目录页自己的页码，直接记
   `dropped(orphan_page)`，不接到任何条目（引线的点号只在页码前面）；
2. **同行条目**（M49-B）：`<head><点线><页码>`——点线是**至少 3 个**点号 / 省略号 / 中点 / 项目符号字符（字符之间可夹空白），
   页码是行尾的 1–4 位阿拉伯数字（可紧贴点线），`head` 非空。点线不足 3 个字符的 `标题 5` **不算**同行条目（按下面的章行 / 节行 /
   标题行处理）。命中后一步建出齐全的条目，**不进状态机的"等页码"状态**：
   - `head` 是章行、中文序号节行或数字节行 → 带号条目，标题取号后面的部分（清理规则不变），页码取行尾数字；
   - `head` 不带号（`习题一`、`前言`）→ 无号条目，`depth = 0`，标题 = 清理后的 `head`；
   - `head` 清理后没有字母 / 汉字（只剩符号）→ 不是同行条目，继续往下判断；
3. **章行**：`第<中文数字或阿拉伯数字>章<标题>`（标题可能为空，在下一行）；`depth = 0`；
4. **中文序号节行**（M49-B）：`第<1–3 个非空白字符>节<标题或空>`；序号字符故意放宽，因为 OCR 常把"四""八"读成 `K`、`/V`。
   `number` 保留行内原文的 `第…节`（规整掉空白，同章行），**`depth = 1`**（章 0、节 1，与数字节号 `1.1` 对齐）；标题可在同一行，
   也可在下一行（沿用状态机"当前条目有号无标题 → 标题行接上"）；
5. **数字节行**：`<数字>.<数字>(.<数字>)?<标题或空>`（`depth` = 点号数；节号与标题可能粘在一起，也可能分两行）；
6. **括号页码子行**（M49-B）：含 `（<1–4 位数字>）` 或 `(<1–4 位数字>)`，且不是上面任何一类行（`一、映射（1）二、函数（3）习题1-1（16）`，
   节下面的子条目行）。**识别后直接忽略**：不建条目、不接到当前条目、**不记入 `dropped`**——它是已知的、此版不使用的附加信息，
   不是垃圾；记入会把 `unresolved + dropped` 的占比推过 `UNUSABLE_RATIO`，让整本目录被误判为不可用。
   **例外**：当前条目带号而没有标题（正在等标题行）时，含括号页码的行就是这个标题（旧版式 `1.1` / `函数的极限（1）` / `..5`），
   按标题行处理，不当子行；
7. **标题行**：其余含中文或字母的行（不含字母、中文的行忽略）。

**状态机只接"当前条目"**（最后创建的那个条目）；**绝不往回接到更早的条目**，否则目录页自己的页码会接到之前缺页码的条目上，
算出错误页码而单调性检查拦不住：

- 同行条目：新建一个齐全的条目（见上，页码已在同一行）；
- 章行 / 节行（含中文序号节行）：新建一个条目（带号，标题可能已在同一行）；括号页码子行：不改变任何状态；
- 标题行：当前条目有节号 / 章号而没有标题 → 接上；当前条目已齐全（有标题且有页码）或还没有任何条目 → **新建无号条目**
  （`习题`、`参考文献` 一类；随后拿到页码才保留，否则 `unresolved`）；当前条目有标题而没有页码 → 孤立标题行，
  `dropped(orphan_title)`（典型是标题换行后的续行）；
- 页码行：当前条目没有页码、且不是两侧带点号的页码行 → 接上；否则孤立页码行，`dropped(orphan_page)`。

收尾：

- 一个条目凑不齐标题与页码就进 `unresolved`（`missing_page` 或 `missing_title`，记下节号与已有的标题 / 页码，**不猜页码**）；
- 标题清理：去掉首尾的标点（`，。、,.；;：:`、空白、全角空白、点号与中点），清理后没有字母 / 汉字的不算标题；无号条目 `depth = 0`；
- **单调性核对**：印刷页码应非递减。取**最长的非递减子序列**保留，其余进 `dropped(non_monotonic)`，**不修正数字**；
  等长的候选里保留靠前的（OCR 多半丢位，如把 `42` 读成 `4`，较小的数更可疑）。

`unresolved` 的原因：`missing_page`、`missing_title`。`dropped` 的原因：`orphan_page`、`orphan_title`、`non_monotonic`，
以及偏移确定后才产生的 `out_of_range`（PDF 页夹不进 `[1, page_count]`；这样的条目不进 `entries`）。

**目录页乱序**（M49-C，`parse_toc` 在拼接各页之前先判断）：扫描件的目录页可能被装订或扫描成乱序（真实例子：PDF 页序里目录的
印刷页码依次从 184、276、1、96 起）。按 PDF 页序拼接后印刷页码不再非递减，单调性核对会把前面一大段条目当成 `non_monotonic`
丢掉。印刷页码本身是唯一不靠猜的顺序依据，所以：

- **页键**：一页里**第一个**带页码的行的页码——同行条目（标题 + 点线 + 页码）或纯页码行（用与上面相同的行分类）；
  两侧带点号的页码（目录页自己的 `·3·`）不算；没有这样的行的页，页键为 `None`；
- 只看有页键的页，按输入顺序：页键**非递减** → **不重排**，输入输出与不判断时逐字节一致（含 `None` 页的位置）；
- 页键**出现递减** → 视为乱序：有页键的页按页键升序**稳定排序**（页键相同的保持原相对顺序）；页键为 `None` 的页紧跟在它在原输入里
  的前一页之后（前一页被移动时随它移动；它是第一页则留在最前）；
- 重排只改页的拼接顺序，不改任何行的内容；`ParseResult` 字段不变，是否重排不对外暴露；
- 局限：重排后原先被拆到两页的跨页条目按新顺序拼接，与现有跨页规则一致；两半之间隔着别的页时可能接不上（页码成为
  `dropped(orphan_page)`、条目进 `unresolved`），由单调性核对兜底。

## 偏移与抽样核对

抽样**只取节条目**（`depth >= 1`）且规整后标题不短于 `TITLE_MIN_CHARS`（初值 3）；**章条目不参与**（奇偶页页眉会重复章标题，整章
任意页都会命中）。从中等距取 `VERIFY_SAMPLE`（初值 5）条（含首尾；不足则全取）。没有这样的条目 → `unverified`，`notes` 含
`no_sections`，偏移为 `None`。

**标题与页的相似度**：标题与页文字都做同一规整（NFKC 全半角统一、小写、去掉所有空白与标点符号），相似度 = 标题与页文字中
**等长窗口（窗口长度取标题长度 ±1）的最佳 `difflib.SequenceMatcher.ratio`**；`>= TITLE_MATCH_RATIO`（初值 0.8）算通过。
**不用**"标题字符按顺序出现在整页文字中的比例"：一页约千字的正文里，短中文标题的字按顺序凑齐几乎总成立，没有区分力。

**偏移**：

- 给了 `offset` → 只核对它（不比较相邻候选）。
- 没给 → **先锚定再核对**：取首个节条目（解析出的条目都有标题与页码，缺页码的进了 `unresolved`，因此不会成为锚点；
  标题须不短于 `TITLE_MIN_CHARS`）为锚点（印刷页 `q`），只在 PDF 页
  `[max(目录末页 + 1, q), min(page_count, q + 目录末页 + OFFSET_SEARCH_MAX)]`（`OFFSET_SEARCH_MAX` 初值 12）内逐页找第一个
  相似度达标的页 `a`，候选偏移 `a − q`；下限取 0 以覆盖"印刷页码把前言也算进去"的书（比 `q` 更靠前的页只会给出负偏移，
  所以不看）；范围内找不到 → `unverified`，`notes` 含 `no_anchor`。
  只对候选及其 ±1（下限 0）抽样核对（最多 `3 × VERIFY_SAMPLE` 个正文页）。取**通过条数最多**的候选（并列时取锚点候选），
  它须满足：通过条数 `>= VERIFY_PASS_RATIO`（初值 0.6）× 抽样条数，否则 `pass_ratio_low`；且比相邻候选**多至少**
  `VERIFY_MARGIN`（初值 2）条，否则 `margin_too_small`。任一不满足 → `unverified`，偏移为 `None`。
- 通过 → `offset` 为该值；`checks` 记录该候选每条抽样的结果（标题、PDF 页、相似度、是否通过），**不写教材正文**；
  不通过时记录最好的候选的结果。`notes` 含 `candidate_passes:<偏移>=<通过>/<抽样数>,...`。

**`verified` 的最终条件**：偏移通过抽样，且解析结果足够完整——

- 目录页范围内没有读不出的页（持续失败，范围的定义见"找目录页"），否则每个这样的页在 `notes` 记
  `toc_page_unreadable:<页>`（同时有 `page_unreadable:<页>:<原因>`）；读不出的页留下的缺口，条目数看不出来，所以单独拦；
- 条目数 `>= 目录页数 × TOC_MIN_ENTRIES_PER_PAGE / 2`，否则 `notes` 含 `too_few_entries`（目录版式可能不被支持）；
- `unresolved + dropped`（含 `out_of_range`）的条数 `<= UNUSABLE_RATIO`（初值 0.3）× 全部解析项，否则 `notes` 含
  `too_many_unresolved`（缺项太多，不让调用方以为目录是完整的）。全部解析项 = 解析出的完整条目 + `unresolved` + 解析阶段的
  `dropped`（`out_of_range` 的条目本来就在完整条目里，不重复计分母）。

不满足就是 `unverified`：索引仍写入（便于查看 `checks`），但 `toc_entries` 返回空。

**`incomplete` 的三处定义**（找目录页、锚点扫描、抽样核对）一律：**不写索引、已识别的页留在 M48 缓存、CLI 退出 4**。绝不把
"没做完"写成 `unverified`（用户会误以为目录版式不被支持）。M48 返回的缺页若是**持续失败**（`failures` 里有 `ocr_failed` 等，
不是时间到了，也不是 `over_limit`）→ 该页按"读不出"跳过、继续，并在 `notes` 写 `page_unreadable:<页>:<原因>`；否则每次 `build`
都是 `incomplete`，用户永远看不到原因。预算（`max_seconds`）从调用开始计时（含等锁），用完后仍向 `source` 取页，
但传一个很小的正数 `EXHAUSTED_BUDGET_SECONDS`（初值 0.001；M48 拒绝 `max_seconds=0`）：M48 读缓存不看时间，已缓存的页照常
返回，没缓存的页进缺页、不会开始识别新页。因此预算用完后重跑，缓存里已有的部分能立刻走完。

## 索引文件、过期与损坏

- 路径 `write_target("staging") / "textbook_toc" / "<resource_id>.json"`；写入前 `mkdir(parents=True, exist_ok=True)`；不新增
  注册表键。路径包含检查两步：`textbook_toc` 解析后在 `staging` 内，索引文件解析后在 `textbook_toc` 内。
- 内容：`schema_version`（1）、`resource_id`、`source_key`、`toc_pages`、`offset`、`entries`（`{title, page, depth}`）、
  `printed_pages`、`verified`、`checks`、`unresolved`、`dropped`、`built_at`（ISO 时间，只作信息）。UTF-8、`ensure_ascii=False`，
  用 `replace_bytes` 原子写。**先算完再写**，写失败（`OSError`）是 `code=write_failed` 的契约错误，旧索引原样保留、不留临时文件。
- `build_toc` 重复运行覆盖旧索引。`unverified` 的结果也写入。
- 读取：文件不存在 → `None`；`source_key` 与当前不一致 → 过期，`None`；**损坏 → `code=index_corrupt` 的契约错误，不静默吞**
  （不是合法 UTF-8 JSON、不是对象、缺字段或类型不对、`schema_version` 不认识、`resource_id` 与文件不符、`printed_pages` 与
  `entries` 不等长、`verified` 却没有 `offset`）。错误只带资源 id 与问题类型，让用户知道要重建；重建（`build`）会覆盖损坏的文件。
- 并发：`staging/textbook_toc/.lock` 取 `filelock.FileLock`（硬锁），**最多等待 `LOCK_WAIT_SECONDS`（初值 300）**，超时抛
  `LockTimeoutError`（CLI 退出 3）；**锁等待计入 `max_seconds`**：等锁上限 `min(LOCK_WAIT_SECONDS, max_seconds − 已用时间)`
  （不小于 0）。M49 的锁与 M48 的识别锁是两把，互不影响（M49 持锁期间 M48 自己再取它的锁）。

## CLI 与退出码

`py -3.12 -m ky textbook-toc <命令> [--workspace P]`，成功时 stdout 一行 JSON：

| 命令 | 输出 |
|---|---|
| `build --resource R [--toc-pages A-B] [--offset N] [--max-seconds N]` | `{resource_id, status, toc_pages, offset, entries, unresolved, dropped, verified, checks, notes}`；`entries` / `unresolved` / `dropped` 只给条数；`no_toc` 与 `incomplete` 时 `toc_pages` / `offset` 为 `null`、条数为 0 |
| `show --resource R` | `{resource_id, toc_pages, offset, verified, built_at, unresolved, dropped, checks, entries: [{title, page, depth}]}`；没有索引 → stderr 一行说明、退出 4 |

`--toc-pages` 接受 `A-B` 或单页 `N`。退出码：`0` `verified`（`show` 打印了索引）；`4` `unverified` / `no_toc` / `incomplete`
（可调整参数重试或继续），以及 `show` 没有索引；`2` 契约错误（含参数错、用法错、M48 的 `ocr_unavailable`、索引损坏）；`3` 锁等待
超时（M49 的锁，或 M48 在读页时的识别锁）。错误信息走 stderr，只含资源 id、页号与问题类型，**不含教材正文与绝对路径**。

## 与 M48 / AI 包装脚本的接口

- 取页文字只经 M48 公开的 `read_pages`（`source` 接缝）：一次一个连续区间，抽样页不连续就逐页调用；M49 不碰 M48 的缓存目录，
  不 import M48 的私有名（`_` 开头）与未导出的内部模块。
- AI 包装脚本"选页"一步：`outline_entries` 非空就用它；为空再试 `toc_entries`；两者都空才退回种子页（M48 种子页规则）。
  **`toc_entries` 在索引文件损坏时抛契约错误；包装脚本把选页一步里的任何错误都按"选页失败，退回种子页"处理，不让损坏的
  索引导致当天停摆。** `entry_range` 把"想读第 i 条"换成页区间，仍受 M48 `MAX_PAGES_PER_CALL` 约束。
- **索引的建立是一次性的、由用户（或决策者）手动执行 `textbook-toc build` 并检查 `status`**；每日运行不触发建索引（OCR 与抽样
  核对可能要几分钟，且结果需要人看一眼）。本规格不实现包装脚本。

## 不做的事

- 自动选页的模型调用、包装脚本本身（另行安排）。
- 双栏目录、无页码目录、四级以上的多级编号、竖排目录：这些版式解析不出来就进 `unresolved` / `dropped` 或 `unverified`，不猜。
  （"标题、点号、页码全在同一行"的单行目录自 M49-B 起支持，见「解析规则」。）
- 自动修正 OCR 数字错误；多版本教材合并；网页类材料；整本预识别。
- 改动 M48、M36、M45、M47。

## 已知局限

- 目录页自己的页码只有"数字两侧都带点号 / 中点"（`·3·`）时才被识别；印成不带点号的纯数字（`3`）时，它长得和页码行一样，
  最后一个缺页码的条目（仍是"当前条目"）会把它接上；通常这个小数字会被单调性核对丢进 `dropped(non_monotonic)`，但不保证。
- 目录末页若条目数不足 `TOC_MIN_ENTRIES_PER_PAGE` 且没有"目录"整行，会被当作"不像目录"而被截掉（自动找时）；已知末页时用
  `--toc-pages` 指定。
- 括号页码子行被换行拆成两行时（M49-B）：后一行含括号页码，照常被忽略；**只有第一行**（括号页码在后一行）没有括号页码，落到标题行
  规则，通常新建无号条目并因缺页码进 `unresolved`（紧跟在缺页码的条目之后时则是 `dropped(orphan_title)`）。已知且接受，**不为此
  新增猜测逻辑**。
  拆行子行的第一行会成为"当前条目"：之后分行的无号条目（`习题一` 加下一行 `..70`）里，`习题一` 成为 `dropped(orphan_title)`，
  页码 `70` 接到这个残片上。
- 完整条目之后出现无号的带括号标题（如 `附录(1)` 加下一行 `..80`）仍会被当子行忽略，下一行的页码成为 `dropped(orphan_page)`（M49-B）。
- 罗马数字页码不支持（M49-B）：`前言 . . . i` 这样的行不产生带页码的条目，该行作为缺页码的无号条目进 `unresolved`；它紧跟在
  缺页码的条目后面时，则变成 `dropped(orphan_title)`。
- 同行条目要求一行一条（M49-B）：单栏、一行一个条目；双栏或一行多条的目录不在支持范围。
- 中文序号节行的序号放宽到 1–3 个非空白字符（M49-B）：目录页内以 `第…节` 开头的正文式句子（如"第二节课…"）可能被误认为节行；
  目录页通常不含这类句子，误认的条目会因缺页码进 `unresolved`，或被单调性核对丢弃。
- 同行条目的标题清理规则不变：标题后的杂散引号等不在清理的标点里，会留在标题中（页码不受影响）。
- 标题长度 4 字的条目有 1 个 OCR 错字时相似度只有 0.75，达不到 `TITLE_MATCH_RATIO`；抽样靠其余条目的通过比例兜底。

## 最小验收命令

```
py -3.12 -m unittest tests.contract.test_textbook_toc tests.contract.test_textbook_text
py -3.12 -c "import ky.__main__"
```

测试全部用合成 PDF（空白页）与替身 `source`，不读 `data/personal/`、不依赖真实 OCR 库。
