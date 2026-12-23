# M22 测试分块与按改动选块

用户决定（2026-11-12）："这个每次都跑一次全量，感觉有点浪费时间，能不能把这两千多条测试化成几个大块，然后每次动只需要测试那一部分的。"

实现 `tests/blocks.yaml`（登记）与 `tools/select_tests.py`（选块与运行）。
契约测试 `tests/contract/test_select_tests.py`。
`AGENTS.md` "验证范围"一节的文字由决策者在用户确认后另改，不属于本规格。

## 细则（W1–W5）

- W1：按模块地图的**域 / 子域**（`docs/模块地图.md` §2.1）把全部测试模块分成若干**块**；每个测试模块恰好属于一块，
  **一个测试块不跨两个域**，大的域可以按子域分成几块；不属于任何域的旁路模块（如 M21）单独成块。
  用户 2026-12-02："它按照时间切，不是按业务切的，这个地方可能需要修改。"（当时地图还没有域这一层，新模块就近塞进现有块，
  一块常跨几个域。）`modules` 字段只给人读，工具不解释，这条由登记时人工遵守。
- W2：提交前由工具按改动文件选块：改到哪块登记的源码、或改到被哪块测试（传递）import 的模块，就跑那一块。
- W3：改到共享底层（注册表、模型、存储格式、测试公共辅助）或**登记之外**的文件，退回全量。
- W4：登记有契约测试兜底：新加测试文件或新加 `ky/` 包不登记就失败。
  新包的测试可先登记在 `pending`，到了自动生效，用户 2026-12-05。
- W5：静态 import 图抓不到的依赖（子进程调用脚本、读数据文件）靠"源码归属"登记；剩下的漏网由周期全量兜底，
  工具记录上次全量的日期并在超过 7 天没有**通过**的全量时提醒；自动合并关卡用 `--full-if-due` 到期改跑全量。
- W6（用户 2026-11-24 同意结构审查的顺序）：按测试类多进程并行运行，结果与串行一致，汇总行格式不变。

## 登记文件 `tests/blocks.yaml`

```yaml
version: 1
full_suite: [路径模式…]   # 改到就跑全量
no_tests:   [路径模式…]   # 改到不需要跑测试（没有测试按路径读它们）
hubs:       [路径…]       # 分发枢纽
companions:              # 改到就附带跑的块；不算归属，未登记的文件照样退回全量
  - {paths: [路径模式…], block: 块名}
blocks:
  - name: core            # [a-z0-9-]+，唯一
    title: 标题
    modules: [M0, M13]    # 模块地图编号，供人读；工具不解释
    sources: [路径模式…]   # 本块拥有的非测试文件
    tests: [点分模块名…]   # 已到的测试；可为空列表
    pending: [点分模块名…] # 可选；省略等于空列表
```

- 路径模式：相对仓库根、`/` 分隔，`fnmatch.fnmatchcase`；`*` 可跨 `/`。
- 块的运行顺序 = 登记顺序。
- `tests` 和 `pending` 合起来不得为空，且同一测试模块在所有块的两类列表中只能出现一次。
  契约测试要求磁盘上的测试模块已登记、`tests` 中的文件存在；`pending` 中的文件可以尚未到齐。
- 生效测试 = `tests` 加上仓库根下 `module_file_path(模块)` 所指文件已存在的 `pending` 模块，
  顺序为先 `tests` 再 `pending`，各自按登记顺序。
- 校验失败（缺键、多余键、类型不对、块名重复、测试模块重复、`version` 不是 1）报带路径的 `SelectTestsError`
  （例：`<登记文件>: blocks[3].tests[2]: duplicate test module tests.contract.test_x`），CLI 退出 2。
  与 `tests` 重复的 `pending` 模块，错误位置指向 `blocks[i].pending[j]`。

## 选块规则 `select_blocks(registry, changed_paths, graph) -> Selection`

对每条改动路径 p（相对仓库根的 POSIX 路径）：

1. p 匹配 `full_suite` → 全量。
2. p 是图里的 `.py` 且解析失败（语法错误）→ 全量（不抛 traceback）。
3. `hit` = `sources` 匹配 p 的块 ∪ 导入关系选中的块：p 对应模块 M 若是生效的测试模块，其块入选；
   所有**传递 import M** 的生效测试模块所在块入选。这里 `pending` 模块在 `ImportGraph.paths` 里即视为已到，
   不另外查磁盘。反向遍历经过枢纽 H 时只**多传一层**：H 本身是 M，
   或 H **直接** import M，才继续经 H 向上，否则停在 H（枢纽 `ky/__main__.py` import 了几十个模块，
   不截断则改任何 `ky/` 文件都选中所有块）。因截断而没选上的块，在输出里打印"X 未选：经枢纽 … 截断，需要时加 --block X"。
   `hit` 非空且 p 匹配某条 `companions` → 附带那一块（源码用 `rglob` 读、import 图看不到的守护测试用它）。
4. `hit` 为空：匹配 `no_tests` → 不需要跑；否则 → 全量（原因"未登记"）。改测试模块本身走第 3 步，不会全量。

已删除的文件不在图里，只按第 1、3（仅 sources）、4 步判断。输出：选中块（登记顺序）、是否全量、每条路径的原因。

图看不到的依赖靠 `sources` 登记：块内测试经子进程 `py -m ky …` 运行 CLI，则该块登记 `ky/__main__.py`；
经真实注册表读真实数据，则登记 `data/*`。cli 块有意不登记 `data/*`（单块约 155 秒），数据改动由周期全量兜底。

## import 图 `build_import_graph(root) -> ImportGraph`

- 节点：`ky/`、`tests/`、`tools/` 下所有 `.py`（跳过 `__pycache__`、`tests/fixtures/`），点分名；`__init__.py` 对应包名。
- 边：`ast` 遍历整个文件（含函数体内的 `import` / `from … import …`，含相对 import）；解析到图里存在的模块，
  同时依赖其所有父包；`from pkg import name` 若 `pkg.name` 是模块就连到它，否则连到 `pkg`。
- 第一个参数是字符串常量的 `__import__(...)` / `importlib.import_module(...)` 也算边。
- 不解析经 `sys.path.insert` 后的裸名 import（这类测试所在块拥有 `tools/*`）。只读源码，不 import 被测模块。

## 命令行 `py -3.12 tools/select_tests.py`

```
(无参数)            列出：改动文件 → 选中的块与原因；不运行
--run               列出并依次运行选中的块
--files A B …       指定改动文件，代替取 git 改动
--base REV          改动 = 工作区相对 REV（缺省 HEAD）
--block NAME        指定块（可多次），不看改动
--full              全量
--full-if-due       选中了块、且 7 天内没有通过的全量时，改跑全量
--full-record PATH  上次全量记录的位置（缺省 cache/select_tests/last_full.json；关卡在工作树里指向主工作区的）
--jobs N            进程数（缺省 8 与 CPU 数取小；1 = 逐块串行）
--list              列出每块：名字、标题、模块号、生效测试模块数及待到提示
--registry PATH     换登记文件（测试用）
```

- 取改动：`git diff --name-only --no-renames -z <base>` ∪ `git ls-files --others --exclude-standard -z`，
  按字节读、UTF-8 解码；git 失败或解码失败退出 2。没有改动打印"没有改动"，退出 0。选中块为空打印"不需要跑测试"，退出 0。
- `--list`：每块显示生效测试模块数；登记了 `pending` 模块的块追加 `，待到 <n>`，只数尚未到的模块。
  每个已到的 `pending` 模块另起一行提示 `<块名>：待到已到 <模块>，可移入 tests`，不影响退出码。
- 串行运行一块 = 子进程 `python -m unittest <该块生效测试模块…>`；串行全量 =
  `python -m unittest discover -s tests -t .`。
  stderr 逐行转发并保留，从中解析 `Ran N tests in Xs` 与 `OK` / `FAILED (…)`（`parse_unittest_summary`）；
  解析失败或退出码非 0 都按失败计。
- 选中的块没有生效测试时，串行和并行都只打印 `<块名> 没有可运行的测试（待到：<模块, …>）`，
  不启动该块的子进程，不算失败，也不计入汇总测试数。
- `--jobs` 大于 1：`tools/parallel_tests.py` 在子进程里列出测试，20 个以内的模块整个作一个单元，更大的按测试类拆；
  有 `load_tests`、或类不能按名字取到的模块不拆。每个单元一个进程（不用线程：测试会 patch
  `datetime` 等模块）。stderr 每个单元一行，失败的附全部输出。一块 = 它各单元之和；单元退出码非 0、摘要解析失败都算失败；单元加载到的用例 ID 与列出的不同，或列出的测试里有
  既没开始、也没报告跳过的（`setUpClass` / `setUpModule` 跳过算它名下全部），单元以非 0 退出。请求的模块列不出测试 → 退出 2。全量的模块 = `discover` 会找到的 `tests/` 包内 `test*.py`。汇总行的秒数是实际等待时间。
- 汇总行（可贴进提交信息）：
  `Test blocks: core, web - Ran <N> tests in <秒>s, OK (skipped=<n>)`；全量以 `Full suite:` 开头；
  skipped 为 0 时只写 `OK`；失败写 `FAILED (failures=<a>, errors=<b>, skipped=<n>) in <块名, …>`。
- 退出码：0 = 只列出或全部通过；1 = 有失败；2 = 登记无效、参数错误、git 失败。
- 上次全量记录 `cache/select_tests/last_full.json`（`last_attempt`、`last_pass`，各有 `date`、`commit`、`summary`；
  临时文件 + `os.replace`）：全量跑完写 `last_attempt`，通过才写 `last_pass`。列出时打印"上次全量通过：…"，其后有没通过的
  全量时再打一行；没有通过记录或 ≥ 7 天时加"建议本次加 --full（周期兜底）"。只提醒，不改选块（`--full-if-due` 除外）。
  记录损坏、或是没有 `last_pass` 的旧格式，当作没有记录。

## 公开函数

`load_registry(path)`、`block_tests(block, root)`（返回块的生效测试模块元组）、
`build_import_graph(root)`、`select_blocks(registry, changed_paths, graph)`、
`changed_files(root, base)`、`parse_unittest_summary(stderr_text)`、`main(argv=None)`；
测试直接调用的辅助：`matches`、`module_file_path`、`run_unittest`、`format_summary`、
`run_selection`、`run_parallel`、`discovered_modules`、`full_is_due`、`last_full_lines`。
`tools/parallel_tests.py`：`list_units(root, modules)`、`run_units(root, units, jobs, on_result)`。

## 最小验收命令

```
py -3.12 -m unittest tests.contract.test_select_tests tests.test_tools_catalog
py -3.12 tools/select_tests.py --list
```
