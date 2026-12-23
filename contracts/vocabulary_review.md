# M41 本地逐词复习记录与抽取

用户 2026-10-14 授权实施《英语词卡复习方案》。本模块独立于 M39、M33 完成事件和
FSRS；不更新掌握度。个人目录由 `state.vocabulary_review` 登记，缺省不启用。

## 公开端口

- `confirm_batch(workspace, subject_id, learned_on, batch_id, cards, *, evidence,
  card_format="vocabulary_v1")`：显式确认已学批次，保存卡片快照、批次和反馈依据。
  相同内容重试幂等；冲突拒绝。
- `record_word_event(workspace, subject_id, day, batch_id, card, *, event_id, action,
  mode, evidence="browser practice", card_format="vocabulary_v1")`：UUID 幂等保存动作；action 为 `skipped`、
  `revealed`、`remembered`、`forgotten`；mode 为 `learning`、`review`、`feedback`。
- `review_candidates(workspace, subject_id, day, *, prior_days_only=False)`：只读已确认
  批次及真实卡片动作候选。返回卡片、来源日期、批次、证据、权重、跳过次数及最近实际
  review 动作日 `last_reviewed_on`。只安排过的内容不会进入候选。
  `prior_days_only=True` 将资格、权重和动作日期全部截止当天零点前，供 M44 使用。
  同科候选按 `(card_format, M58 review_key)` 合并并按该二元组排序；全是词汇时顺序不变。
- `select_review_cards(workspace, subject_id, day, minutes, *, cards_per_minute=3)`：
  按科目及日期稳定随机种子、权重无放回抽取，返回实际词卡、完整候选及来源。
  2026-10-18 用户要求：每科每天最多 50 个，返回 `card_limit=50`。
- `select_review_candidates(subject_id, day, minutes, candidates, *, cards_per_minute=3,
  target_count=None, unreviewed_first=False)`：对已加载候选快照选词，不重读数据库。数量还受
  可选目标约束。`unreviewed_first=True`（M44 使用，用户 2026-11-23）先抽完 `last_reviewed_on`
  为空的词再抽其余词；缺省行为不变。

跳过或反馈遗忘后权重为 3，普通词为 1；揭义不降权。只有明确“我已记住”自评恢复为 1。
3 倍是抽取相对权重，不承诺固定占比；不重复抽词。默认每分钟最多 3 张（浏览与回忆合计
约每词 20 秒），5 分钟最多 15 张；预算取 M33 今天正式入选的分钟，不增加学习时间。
实际数量为 `min(实际已学候选数, 当天正式复习分钟 × cards_per_minute, 50)`，
随已学范围和正式预算增减，不固定抽满 50，也不把新发放但未学的词补入。

启用 M44 后，词数目标和整科参考分钟采用 `contracts/review_sessions.md`，
不再累加历史词汇任务或沿用路线的 5 分钟配额；实际词卡由同一快照一次抽取，
M16 与 M36 复用。以上逐条合计规则仅用于未启用 M44 的既有路径。
启用 M44 时 3 倍权重只在同一层（未复习 / 复习过）内起作用，未复习层先抽完。
“复习过”以页面上的 review 动作为准（揭义、跳过、记住都算）：只在心得里写“英语复习做完”
而没有点页面，这些词不算复习过，次日仍在优先层。

## 接入和存储

确认和动作写入由 M58 按格式验证。词卡写入仍要求科目有 `vocabulary` 特性；概念卡只要求科目已登记。
记录、候选行缺省 `card_format` 即 `vocabulary_v1`，仅非词汇格式带该键，以保留旧 UUID 的内容比对。
读端口按已登记科目查询；此支持不自动启用概念卡的生产确认或 M44 排配。

M16 今日入选的词汇 feature 科目使用 M39。历史页面可练但不记录新动作。
2026-10-18：同科多条入选任务合计复习分钟，仅读取/抽取一次同科每日词卡；页面在
今日待复习最上方展示一个共享词卡组。其他科目的原相对顺序不变，底层正式入选项、
到期日、完成与调度状态不变；不会每条词汇任务各抽一遍导致重复或超过每日上限。
`POST /vocabulary/event` 校验来源；学习卡片来自 M36 对应任务，复习来自 M41 候选。
表单 `word` 是卡片标识；学习格式取任务条目，复习表单只有非词汇格式附 `card_format`，避免同标识误配。
候选只计显式确认的批次及真实卡片操作；动作不宣告整批完成、答对、FSRS 或掌握度。

数据库为登记目录下 `practice.sqlite`；SQLite 事务发布不可变记录。相同 UUID 与内容
重试不重复计数，重启后仍有效；冲突报契约错误。只读不创建库。
浏览器暂存待提交动作，顺序提交，刷新可重试原 UUID。保存失败须明确显示并可重试；
浏览器也无法暂存时提示保持页面，离开弹提醒。揭义后的“下一个”不作记住证据。

M36 `daily-content input` 添加 `context.vocabulary_reviews`，读取当天预算及 M41 状态。
每日生成核对昨日正式内容和真实反馈，通过公开端口显式确认新学批次；不能把投放当完成。

## 最小验收

`tests.contract.test_vocabulary_review`、`tests.contract.test_web_vocabulary`、
`tests.contract.test_vocabulary_practice`；M36 输入与 M38 新旧兼容只跑对应单项。
覆盖确认批次、幂等、3 倍、揭义不降权、预算、跨日、失败可重试，并实际操作词卡。
