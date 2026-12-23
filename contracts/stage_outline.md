# M42 阶段分日大纲

用户2026-10-16批准：阶段先排出分日章节大纲；网页可展开日期，再按真实反馈生成、调整当天课程。
本模块独立于长期预算路线M11、阶段内容M35/M37和正式课程M36，不创建完成或掌握记录。

## 公开端口

- `save_stage_outline(workspace, outline, *, confirmed)`：采用与当前教学阶段绑定的原始大纲。
- `revise_outline_day(workspace, outline_id, day, subjects, *, reason)`：追加当天安排修订；
  日期必须是基线日或追加天。
- `extend_stage_outline(workspace, outline_id, days, *, reason)`：在基线之后追加若干天，见“追加天”。
- `check_outline_extension(workspace, outline_id, days, *, reason, window_end_exclusive=None)`：
  **只读**，按与 `extend_stage_outline` 同一份实现校验，返回规范化的记录，不写任何文件，见“追加天”。
- `load_stage_outlines(workspace)`：读取原始大纲及各日最新安排（含追加天）；未登记返回空列表。
- `daily_outline_context(workspace, day, stage_key)`：按教学阶段键和日期取得生成依据。
- `stage_outline(workspace, day, stage_key)`、`outline_scope(outline, day, subject_id)`、
  `outline_baseline_scope(outline, day, subject_id)`、`unconsumed_day(outline, previous_day, mode)`：
  只读的大纲读取辅助，见“大纲读取辅助”。

登记可选目录 `state.stage_outlines`。只读不创建目录；已登记但格式或目录无效报契约错误。
个人数据只登记本地补充注册表。参数先校验，文件错误转带路径的ContractError。

## 格式与持久化

输入大纲精确包含 `stage_key, title, start, end_exclusive, days`。
日期为ISO字符串，连续逐日覆盖右开区间；区间必须在同一M35/M37教学阶段内。
每个日期项为 `{date, subjects}`；subjects为非空列表，元素精确为
`{subject_id, scope}`，科目来自阶段内容，scope为章节与预计内容的非空文本。
同一天科目不重复，不从Markdown路线反推结构。

采用时附 `schema_version=1, outline_id`，保存为 `outline--<UUID>.json`，只写一次。
同阶段同大纲重试复用；不同大纲不能覆盖原版。调整用独立日修订，不重建原始大纲。
日修订格式为 `schema_version, outline_id, date, revision, subjects, reason`，
保存在 `revisions/revision--<UUID>--<date>--rN.json`。最高连续修订为当前安排，旧版保留。
同一最新内容与原因重试复用；临时写入、重读核对后用os.link发布，不覆盖目标。
发布前中断无正式记录，发布后重试可读回，无需单独活动指针。

读取返回每个原始日期项，并附 `current_subjects, revision, reason`。
调整不证明学习发生；看过页面和已有正式课程均不显示为“已完成”。
历史阶段的修订仍保留可查看；正式采用新阶段后，不能用旧阶段大纲驱动新阶段生成。

## 追加天

阶段被 M37 延续记录（`contracts/initial_stage.md`「阶段延续记录」）延长窗口后，基线之后的日期用
追加天补行；基线本身不可覆盖，仍须连续覆盖它自己的窗口。

只写一次的记录 `extension--<outline_id>--<n>.json`（`n` 从 1 连续）：
`{schema_version: 1, kind: "outline_extension", outline_id, days: [{date, subjects}], reason}`。
`days` 非空，日期严格递增，且晚于基线末日与此前所有追加天的最大日期；**允许空档**（追加天之间、
基线与追加天之间都可以有没有行的日期，系统不补）；`subjects` 的形状与科目校验同基线，写入时科目还须
属于当前阶段内容。`extend_stage_outline` 先校验参数，写前确认每个日期落在**当前生效阶段窗口**内
（`active_learning_stage` 已含延续窗口，所以先写 M37 窗口再写行；被历史序号更大的阶段压住的日期
不在窗口内，被拒）。同内容重复提交返回已有记录；发布走与基线相同的 `os.link` 只写一次，
目标已存在即报 `ContractError`。记录文件损坏、文件名不符、`n` 不连续，读取时 `ContractError`。

`check_outline_extension` 与 `extend_stage_outline` 共用同一份校验（参数、日期次序、科目、当前生效阶段），
区别只有不写文件；已保存的同内容记录原样返回。可选的 `window_end_exclusive`（日期）把“当前生效阶段”
换成“假设该阶段键的 M37 窗口已延长到该日”（`active_learning_stage_if_extended`），让调用方在窗口记录
写入之前就能核对追加天，这样“先写窗口、再写追加天”的两步不会在第二步才失败。

合并视图：`load_stage_outlines` 返回基线日加追加天，每行同样附 `current_subjects, revision, reason`，
追加天的 `revision` 起始为 0，可被 `revise_outline_day` 修订；空档日期没有行，
`daily_outline_context` 取不到行时仍返回 `None`。输出的 `end_exclusive` 在有追加天时取
**当前生效 M37 窗口末日**与**最后追加日 + 1** 中较大者（电脑停了几天后窗口可能已延到更晚，
而最后一行早已过去，取较大者才不会让每日生成卡住）；没有追加天时 `end_exclusive` 就是基线值，
整个输出与引入追加天之前的实现逐字节一致。`start` 与 `stage_key` 不变。

## 大纲读取辅助

2026-11-19（M53 阶段衔接，决策 D4）：下面四个函数原是 M45 `ky.daily_routine.common` 的内部辅助，M45 与 M53 都要读
大纲，所以提升为 M42 公开函数（`ky.stage_outline`，实现在 `view.py`）；签名与行为与搬迁前逐字相同。它们只读
`load_stage_outlines` 返回的已保存大纲，不写文件。

- `stage_outline(workspace, day, stage_key)`：窗口含 `day` 且 `stage_key` 等于给定键的已保存大纲，没有（或
  `stage_key` 为 None）返回 `None`。
- `outline_scope(outline, day, subject_id)`：`day` 当天该科的**当前**范围（含日修订）；没有行或没有该科返回 `None`。
- `outline_baseline_scope(outline, day, subject_id)`：同一天该科的**原定**（修订前）范围。
- `unconsumed_day(outline, previous_day, mode)`：U(s)，即该科在大纲里第一个还没消费的日期。`mode` 只能是
  `new` / `reissue`，否则 `ContractError("unknown subject mode")`；`new` / `reissue` 是 M45 的概念（上一课之后
  接着学，还是重学上一课），M42 只按值计算：`reissue` 取上一课当天，`new` 取其次日，都不早于窗口起点；落在窗口之外
  返回 `None`。

与 `daily_outline_context` 的区别：`daily_outline_context(workspace, day, stage_key)` 为 M36 生成当天课程提供
**一天**的依据（`outline_id`、`title` 与当天行：原定 / 当前范围、修订原因），返回 `None` 表示取不到当天行；本节的函数面向
**整份大纲**，按日期与科目取范围、算未消费日，供 M45 判定顺延与 relay、M53 计算延续与接续，不为生成输入服务。

## 接入

M36已登记M42时，输入增加 `stage_outline`，含当天原定/当前范围和修订原因。
新生成日期缺匹配大纲时进入blockers；已有正式内容的读取和修订不被追溯阻断。
正式复习和预算仍由既有端口控制。AI先核对反馈，必要时调用日修订，再重新建立M36输入；
正式内容提交前的大纲变化同样导致旧输入过期。网页GET不生成或修订任何内容。

M16 `/route` 正文先展示每周学习安排，再展示既有阶段复盘，学习路线总览放在最底部。
阶段可原生折叠；阶段内以周一至周日分组，日期为行、科目为列呈现课表。
阶段首尾不足一周时只展示已安排的日期，不填充额外任务。当前安排直接展示，
有修订的日期额外提供可展开的原定范围与调整原因。
每周日期标题可点击折叠，默认只打开包含查看日的一周；阶段尚未开始或已经结束时，
打开距离查看日最近的一周，其他周折叠。旧阶段也使用相同规则，外层仍默认折叠。
正式内容存在时给 `/study-content?date=D` 入口，否则显示“待生成”。
长期路线恢复阶段序号及有意义的名称和学习范围，不展示旧预算日期或当前阶段标记，
避免与具体教学日期混淆；不修改预算路线日期或配额。

用户2026-10-16补充：展示按学习阶段/月份和日期分割，不按章节作分组标题。
所有原定日期中完全相同的固定科目范围在阶段顶部只展示一次，表格和日原定区域不重复；
某日调整了该范围时，具体变化仍在当日显示。生成输入仍保留完整范围。
新版教学阶段优先展示，其他阶段和旧版日程保留在单独折叠区；教学阶段经M37公开适配器
按查看日期或最近未来阶段选择，不从stage_key字符串推断版本。
同日最新决定：原“按时间回顾”区域与入口暂时撤下，以后作为独立需求实现。
已发布课程继续保存，课表课程状态复用一次M36历史读取；旧阶段也采用相同的周课表。

## 本包最小验收

`tests.contract.test_stage_outline`：追加天（递增、空档、窗口、非法科目、合并视图末日、修订追加天、
文件损坏）与无追加天时和固定提交的逐字节对照；原版与重试、追加修订与恢复、非法日期/科目、缺大纲阻断、
生成输入包含当前安排及过期输入拒绝、HTTP折叠/状态/入口与GET只读。
本次交互追加验收：固定规则仅出现一次且当日例外可见、首周六日/完整周/末尾部分周、
日期不遗漏或新增、课程入口/待生成状态、回顾入口撤下、旧阶段同样采用周课表、
当前采用阶段与历史版本分开显示、学习路线位于正文最底部；
仅重跑本模块和受影响的路线页单项。
既有受影响模块：`tests.contract.test_daily_learning_content`、
`tests.contract.test_layout_versions`，M0登记由新增契约中的实际注册表加载覆盖。
仅跑上述模块，未跑全量或冒烟；实际本机页面需重载服务并核对展开交互。
