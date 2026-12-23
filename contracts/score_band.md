# M84 分数段参考

本端口校验单个考试上下文的分数段参考表，并针对明确查询给出逐档可用性判定。
它不依赖工作区注册表、知识树或其他业务模块。

## 文件格式与校验

文件为 UTF-8 YAML，固定字段映射恰含下述字段。重复键、缺键和未知键均拒绝。
所有文本须去除首尾空白后非空，读取时保留原文。

- 根字段为 `schema_version`、`kind`、`reference_id`、`context`、`granularity`、
  `provenance`、`quality`、`bands`。版本为严格整数 1，kind 为 `score_band_reference`。
- `context` 包含 `region`、`institution`、`program`、`exam_year`、
  `exam_combination`、`population`。年份为大于等于 1 的严格整数，其余为文本。
- `granularity` 为 `banded_individual` 或 `whole_cohort_aggregate`。
- `provenance.sources` 为非空列表。每项含唯一 `id`、`role`、`authority`、
  `publisher`、`title`、`locator`。role 为 `primary` 或 `independent`，恰有一个
  primary。authority 为 `official`、`institutional` 或 `third_party`。locator 含
  `kind`、`value`、`detail`，kind 为 `url`、`publication`、`archive` 或 `other`。
- `provenance.independent_verification` 含 `status`、`scope`、`source_ids`。
  status 为 `confirmed`、`not_confirmed` 或 `conflict`，scope 为 `full_table`、
  `partial` 或 `none`。source_ids 为字符串列表，无重复，只引用 independent 来源，confirmed 时非空。
- `quality.review` 含 `rating`、`reviewer`、`reviewed_on`、`note`。rating 为
  `high`、`medium`、`low` 或 `unrated`。unrated 可将 reviewer 和 reviewed_on 设为
  null，其他评级要求非空 reviewer 和有效的严格 `YYYY-MM-DD` 日期字符串。note 为
  null 或非空文本。
- `bands` 为非空列表，每项含唯一 `id`、`total_score_band`、`sample_size`、`subjects`。
  样本量为大于等于 1 的严格整数。banded_individual 的区间含 `min` 和 `max`，均为
  有限非负数，min 不大于 max，各闭区间不能重叠。whole_cohort_aggregate 恰有一档，
  其区间为 null。档位保持文件顺序。
- `subjects` 为非空映射，键为科目 ID，每科恰含 `n` 和 `statistics`。n 是大于等于
  1 且不超过档位样本量的严格整数。statistics 为非空映射，只允许 `mean`、`median`、
  `p25`、`p75`、`min`、`max`、`stddev`，值为有限非负数。存在的统计量须满足
  `min <= p25 <= median <= p75 <= max` 及 `min <= mean <= max`。

严格整数拒绝布尔值，数值拒绝布尔值、NaN 和无穷大，区间与统计量数值转换为 float。
低可信来源可登记，可信度在门禁中判定。

## 公开端口

`ky.score_band` 导出 `load_reference(path)`、`validate_reference(raw, *, source)` 和
`eligible_band(reference, query)`，以及 `SourceLocator`、`ProvenanceSource`、
`IndependentVerification`、`Provenance`、`ReviewAssessment`、`QualityAssessment`、
`ScoreBandContext`、`ScoreInterval`、`Statistic`、`SubjectDistribution`、`ScoreBand`、
`ScoreBandReference`、`ScoreBandQuery`、`RejectionReason`、`BandDecision`、
`EligibilityReport`。记录均为冻结 dataclass，序列字段为 tuple。

`load_reference` 读取一次文件，文件及 YAML 错误以文件路径作为 `ContractError.path`，
结构错误以字段路径报告。`validate_reference` 校验数据并返回不可变记录。
`eligible_band` 校验类型和查询参数，纯计算且不修改输入。查询上下文各字段遵守文件
中的相同约束，必需科目和统计量为非空、无重复 tuple，统计量名须合法。最小样本量为
严格正整数，目标总分可为 null 或有限非负数。

## 判定顺序

上下文逐字段精确匹配，不匹配时每档只返回 `context_mismatch`，消息列出不匹配字段。
匹配时按文件顺序处理每档，按下列顺序收集所有原因。

1. `target_score_outside_band` 表示目标总分不在存在的闭区间内。
2. `not_band_level_individual` 表示数据不是档位个人数据。
3. `primary_source_not_official` 表示 primary 来源不是官方来源。
4. `independent_verification_conflict` 表示印证冲突。否则，印证未确认、范围非全表、
   或引用的独立来源没有发布者不同于 primary 者，返回 `independent_verification_missing`。
5. `review_not_high` 表示评级非 high。
6. `sample_size_below_minimum` 表示档位样本量不足。
7. 按查询科目顺序检查 `missing_subject`。已存在科目按查询统计量顺序检查每个
   `missing_statistic`，随后检查 `subject_sample_size_below_minimum`。

无原因的档位通过。额外科目与统计量不会导致拒绝。

## 命令行

`ky score-band check --reference FILE [--json]` 校验文件。
```text
ky score-band eligible --reference FILE --region TEXT --institution TEXT --program TEXT
    --exam-year YEAR --exam-combination TEXT --population TEXT --subject ID --statistic NAME
    [--min-sample-size N] [--total-score SCORE] [--json]
```

该命令判定档位。科目和统计量选项可重复，
最小样本量默认 10。JSON 输出 check 的 reference_id 和 bands 数量，或完整判定报告。
退出码 0 表示命令成功，包括零通过，2 表示契约错误，3 表示参数错误，帮助返回 0。

## 不做

本模块不搜集或认证来源、不推断缺失统计量、不跨上下文合并、不预测录取，且不写文件。
