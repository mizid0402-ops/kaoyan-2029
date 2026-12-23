# 查漏补缺（M46）

用户提出缺口或修改要求时使用。课程日期 D = 今天（Asia/Singapore）。在本仓库根目录运行命令，Python 一律 `py -3.12`。
只改 D 当天的课程，补缺占用当天的学习时间；不生成、不修改 D 以前的课程。

## 第 1 步：读包
运行 `py -3.12 -m ky gap-fill prepare --date <D>`，完整阅读 `staging/gap_fill/<D>/pack.md`。
`course` 为空：告诉用户今天还没有正式课程，先按 `prompts/daily_routine.md` 生成，然后停止。

## 第 2 步：记下用户的话
- 用户说的是学习情况（“PCB 没懂”“练习没做完”）：保存为学习记录并按 `prompts/learning_notes.md` 写解释，放进 `note_interpretations`。
- 用户说的是修改要求（“今天英语换成第十三批”“408 按 10 月大纲走”）：放进 `planning_notes`，不当作学习记录。

## 第 3 步：决定怎么改（一次可组合多项）
- 补缺任务：找 `recent_tasks` 里对应的来源任务，写一个针对缺口的补练或补讲任务，标 `supplement_of`；知识点只能取来源任务的子集。
- 修改当天任务：在 `tasks.replace` 写新任务；不改的写进 `tasks.keep`。
- 修正大纲：当前阶段窗口内用 `outline_changes`；要改阶段路线用 `stage_revision`（程序会追加修订同一计划）。
- 词批：背完的写 `vocabulary_confirmations`；要发新批写 `vocabulary_batch` 和 `cards.tsv`（制表符分隔，列为 word、rank、meaning、uk_ipa、dictionary_url、example）。
- 原话明确说学完某批概念卡时也写 `vocabulary_confirmations`；补缺没有默认确认。
  pack 有多个词汇科目时，`vocabulary_batch` 写成列表，每个出批科目一行 `{subject_id, cards_file, title}`，各科用自己的 `cards.tsv`；只有一个词汇科目时照旧写映射。
  例：`vocabulary_batch: [{subject_id: <本科ID>, cards_file: <本科目录>/cards.tsv, title: <本科批次名>}]`。
每科所有任务的分钟之和不能超过 `budget.new_minutes_by_subject`。放不下时，缩减原任务分钟（内容不变），或把原定内容写进 `defer` 整段推迟到明天，
并在 `outline_changes` 里把今天该科的大纲改成补缺内容。

`tasks.replace` 的 `task` 和每个 `tasks.supplements` 都是完整任务，必须写 `subject_id`
（连同 title、knowledge_point_ids、stage_item_index、quantity、minutes、citations）。按顺序选格式（P2-8）：

1. 重学由程序复制，不写内容；已有任务原样保留时，`keep` 也只列下标。
2. 只在替换 `lesson_layout.legacy_review` 中本科原本带序号的复习任务时，写五节综合复习
   `body_file`，不发新批。补缺不借用复习块例外。
3. `lesson_layout.subjects` 里的科目按清单顺序和每块 `writing_instructions` 写
   `lesson_blocks`，不写顶层 `body_file` 或 `cards_file`。例如：

   ```yaml
   lesson_blocks:
     - {id: "<文字块 ID>", markdown_file: section.md}
     - {id: "<卡片块 ID>", cards_file: cards.tsv}
   ```

   只交选单要求的块。出新词批时，批和词卡块引用同一个 bundle 文件。
   含概念卡板块的科目不能写 `supplements`，仍可整科 `defer`。替换原概念卡任务时板块只写
   `{id, card_ids}`，逐项按原顺序照抄 pack `course.tasks` 中该任务的 `concept_card_ids`。
   原任务没有概念卡时不能新增概念卡板块；不写卡面、不出新概念卡批。
4. 其余照旧写五节 `body_file`；词汇科目可加 `cards_file`，旧 `study_mode: cards` 出卡时只写卡片。
最小形状示例（科目、知识点、资料与日期都换成 pack 里的真实值）：

```yaml
tasks:
  keep: [1]
  replace:
    - index: 0
      task:
        subject_id: <科目 ID>
        title: <标题>
        knowledge_point_ids: [<知识点 ID>]
        stage_item_index: 0
        quantity: 1
        minutes: 20
        body_file: body-replace.md
        citations:
          - resource_id: <资料 ID>
            locator: {type: quote, quote: <原文>}
  supplements:
    - subject_id: <科目 ID>
      title: <标题>
      knowledge_point_ids: [<知识点 ID>]
      stage_item_index: 0
      quantity: 1
      minutes: 12
      body_file: body-supplement.md
      citations:
        - resource_id: <资料 ID>
          locator: {type: quote, quote: <原文>}
      supplement_of: {date: <来源日期>, task_index: 1}
```

## 第 4 步：写正文
只有走旧正文的补缺和替换任务遵守 `prompts/daily_learning_content.md` 的五节要求：学习目标 / 知识讲解 / 最小例子 / 练习 / 完成标准，
练习后写“先独立作答，再往下核对”和三级标题“答案与解析”；学习目标第一段写清这次补的是哪一处、为什么补。

## 第 5 步：提交
在 `staging/gap_fill/<D>/` 写 `bundle.yaml`，先 `py -3.12 -m ky gap-fill submit --bundle staging/gap_fill/<D> --dry-run`，通过后去掉 `--dry-run` 正式提交。
失败按报错修改后重跑；程序拒绝且无法安全处理时，报告具体冲突并停止，不绕过校验。

## 第 6 步：发布与汇报
正式提交成功后运行 `py -3.12 data/personal/site_sync/prepare_release.py --date <D>`；`site.published` 为 true 且 `latest_formal` 等于 D 才说“已发布”。
向用户简报：改了哪些任务、补了什么、大纲怎么调整、各科今天总分钟。不说“已学会”“已完成”。
