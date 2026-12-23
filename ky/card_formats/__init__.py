"""M58 card formats (contracts/card_formats.md).

Public ports: CARD_FORMATS, check_card_format, validate_cards, card_key, review_key,
card_text, render_practice.
"""

from ky.models import ContractError
from ky.vocabulary_practice import (
    render_card_practice,
    render_vocabulary_practice,
    validate_vocabulary_cards,
)


CARD_FORMATS = ("vocabulary_v1", "concept_v1")
_CONCEPT_FIELDS = {"card_id", "question", "answer"}
_CONCEPT_LABELS = {
    "eyebrow": "每日概念卡",
    "browse": "浏览卡片",
    "review": "顺序复习",
    "round": "乱序回忆",
    "previous": "上一张",
    "next": "下一张",
    "show": "揭晓答案",
    "skip": "跳过",
    "remember": "我已记住",
    "advance": "下一张",
    "repeat": "再练跳过的卡",
    "restart_browse": "重新浏览全部卡",
    "restart_review": "重新复习全部卡",
    "start": "开始乱序回忆",
    "browse_hint": "逐卡揭晓后可开始乱序回忆；揭晓不会自动记作已记住。",
    "review_hint": "按顺序复习；点击我已记住会显示答案，核对后点下一张；不会的可跳过。",
    "reveal_label": "显示 {front} 的答案",
    "result": "本轮查看答案 {viewed} 个，跳过 {skipped} 个。",
    "complete": "本轮练习完成",
    "save_initial": "练习动作会自动保存到本地",
    "save_retry": "重试保存",
    "save_pending": "正在保存练习动作…",
    "save_done": "练习动作已保存到本地",
    "save_deferred": "尚未保存到本地库，动作已暂存；请重试。",
    "save_failed": "尚未保存，浏览器也无法暂存；请保持页面并重试。",
}


def check_card_format(card_format: object, path: str) -> None:
    """Reject unknown formats at the caller's field path."""
    if card_format not in CARD_FORMATS:
        raise ContractError("unsupported card format", path)


def validate_cards(card_format: str, cards: object, path: str) -> None:
    """Validate one homogeneous card list at the caller's storage path."""
    if card_format == "vocabulary_v1":
        try:
            validate_vocabulary_cards(cards)
        except ContractError as exc:
            suffix = exc.path.removeprefix("vocabulary_cards")
            raise ContractError(exc.message, path + suffix) from exc
    elif card_format == "concept_v1":
        _validate_concept_cards(cards, path)
    else:
        check_card_format(card_format, path)


def _validate_concept_cards(cards: object, path: str) -> None:
    if not isinstance(cards, list) or not cards:
        raise ContractError("expected non-empty concept cards", path)
    seen = set()
    for index, card in enumerate(cards):
        field = f"{path}[{index}]"
        if not isinstance(card, dict) or card.keys() - {"source"} != _CONCEPT_FIELDS:
            raise ContractError("invalid concept card fields", field)
        for key, value in card.items():
            if not isinstance(value, str) or not value.strip():
                raise ContractError("expected non-empty text", f"{field}.{key}")
        key = card["card_id"]
        if key in seen:
            raise ContractError("duplicate concept card ID", field + ".card_id")
        seen.add(key)


def card_key(card_format: str, card: dict) -> str:
    return card["word"] if card_format == "vocabulary_v1" else card["card_id"]


def review_key(card_format: str, card: dict) -> str:
    key = card_key(card_format, card)
    return key.casefold() if card_format == "vocabulary_v1" else key


def card_text(card_format: str, card: dict) -> str:
    return card["word"] if card_format == "vocabulary_v1" else card["question"]


def render_practice(card_format: str, cards: list[dict], *, event_context: dict | None = None,
                    review_mode: bool = False) -> str:
    if card_format == "vocabulary_v1":
        return render_vocabulary_practice(cards, event_context=event_context,
                                          review_mode=review_mode)
    faces = [
        {"key": card["card_id"], "front": card["question"],
         "sub": card.get("source", ""), "back": card["answer"]}
        for card in cards
    ]
    return render_card_practice(faces, labels=_CONCEPT_LABELS, event_context=event_context,
                                review_mode=review_mode)
