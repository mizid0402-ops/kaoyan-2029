# M58 卡片格式

P4a 定义卡片的字段、标识、摘要和练习正副背面。P4b 已接按科词库与多科词批，由 M0 登记、M45/M46 出批。
P4c-1 已接概念卡出批与确认：M59 读卡册，M45 出批、M45/M46 确认，M46 不出新概念卡批。
本模块不生成、出批或确认卡，也不分配复习分钟。
存档板块保留 `card_format`；其他卡片记录和输出缺省即 `vocabulary_v1`，
只有非词汇格式写 `card_format`。

| 格式 | 卡片字段 | 卡片标识 | 复习合并键 | 摘要 |
|---|---|---|---|---|
| `vocabulary_v1` | `word, pronunciation, meaning`（M39） | 原样 `word` | `word.casefold()` | `word` |
| `concept_v1` | `card_id, question, answer`，可另有 `source` | 原样 `card_id` | 原样 `card_id` | `question` |

概念卡列表非空，每张卡只能含上列字段；字段值必须是去两端空白后非空的字符串。
同列表 `card_id` 不得重复；检查不改写原值。概念卡的题目在正面，`source` 在副行（缺省为空），
答案在背面。概念卡界面用“每日概念卡”“揭晓答案”等，交互机制复用 M39。

## 公开端口（`ky.card_formats`）

- `CARD_FORMATS = ("vocabulary_v1", "concept_v1")`。
- `check_card_format(card_format, path) -> None`：不在 `CARD_FORMATS` 中时报
  `ContractError("unsupported card format", path)`。
- `validate_cards(card_format, cards, path) -> None`：词汇转交 M39 校验并把错误位置改为 `path`
  前缀；概念卡按上表校验；未知格式报 `ContractError("unsupported card format", path)`。
- `card_key(card_format, card) -> str`、`review_key(card_format, card) -> str`、
  `card_text(card_format, card) -> str`：对已验证的卡按上表取值。
- `render_practice(card_format, cards, *, event_context=None, review_mode=False) -> str`：
  转交 M39 词卡入口或通用卡片入口，事件上下文由调用方提供。无事件上下文时，两种格式均可在
  页面练习但不保存动作。

契约验收：`py -3.12 -m unittest tests.contract.test_card_formats`。
