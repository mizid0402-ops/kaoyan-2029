"""M39 vocabulary card validation and format-independent standalone widget rendering.

See contracts/vocabulary_practice.md. Public ports are
``validate_vocabulary_cards``, ``render_vocabulary_practice`` and ``render_card_practice``.
"""

from html import escape
from pathlib import Path
import json

from ky.models import ContractError


_CARD_FIELDS = {"word", "meaning", "pronunciation"}
_ASSETS = Path(__file__).with_name("assets")
_LABELS = {
    "eyebrow": "每日词卡",
    "browse": "浏览词卡",
    "review": "顺序复习",
    "round": "乱序回忆",
    "previous": "上一词",
    "next": "下一词",
    "show": "揭晓释义",
    "skip": "跳过",
    "remember": "我已记住",
    "advance": "下一个",
    "repeat": "再练跳过的词",
    "restart_browse": "重新浏览全部词",
    "restart_review": "重新复习全部词",
    "start": "开始乱序回忆",
    "browse_hint": "逐词揭晓后可开始乱序回忆；揭晓不会自动记作已记住。",
    "review_hint": "按顺序复习；点击我已记住会显示中文，核对后点下一个；不会的可跳过。",
    "reveal_label": "显示 {front} 的中文",
    "result": "本轮查看释义 {viewed} 个，跳过 {skipped} 个。",
    "complete": "本轮练习完成",
    "save_initial": "练习动作会自动保存到本地",
    "save_retry": "重试保存",
    "save_pending": "正在保存练习动作…",
    "save_done": "练习动作已保存到本地",
    "save_deferred": "尚未保存到本地库，动作已暂存；请重试。",
    "save_failed": "尚未保存，浏览器也无法暂存；请保持页面并重试。",
}


def validate_vocabulary_cards(cards: object) -> None:
    """Reject malformed card lists before they reach HTML rendering."""
    if not isinstance(cards, list) or not cards:
        raise ContractError("expected non-empty vocabulary cards", "vocabulary_cards")
    seen = set()
    for index, card in enumerate(cards):
        field = f"vocabulary_cards[{index}]"
        if not isinstance(card, dict) or set(card) != _CARD_FIELDS:
            raise ContractError("invalid vocabulary card fields", field)
        for key in ("word", "meaning", "pronunciation"):
            value = card[key]
            if not isinstance(value, str) or not value.strip():
                raise ContractError("expected non-empty text", f"{field}.{key}")
        normalized = card["word"].casefold()
        if normalized in seen:
            raise ContractError("duplicate vocabulary word", f"{field}.word")
        seen.add(normalized)


def render_vocabulary_practice(cards: object, *, event_context: dict | None = None,
                               review_mode: bool = False) -> str:
    """Return a self-contained widget with a readable no-script card list."""
    validate_vocabulary_cards(cards)
    faces = [
        {"key": card["word"], "front": card["word"],
         "sub": card["pronunciation"], "back": card["meaning"]}
        for card in cards
    ]
    return render_card_practice(faces, labels=_LABELS, event_context=event_context,
                                review_mode=review_mode)


def render_card_practice(faces: list[dict], *, labels: dict, event_context: dict | None = None,
                         review_mode: bool = False) -> str:
    """Render the faces and labels supplied by the card format (P4a-2)."""
    if type(review_mode) is not bool:
        raise ContractError("expected boolean", "review_mode")
    escaped_faces = [{key: escape(value) for key, value in face.items()} for face in faces]
    rows = "".join(
        "<li data-vocab-card data-key='{key}' data-front='{front}' "
        "data-sub='{sub}' data-back='{back}'></li>".format_map(face)
        for face in escaped_faces
    )
    no_script = "".join(
        "<li><strong>{front}</strong> {sub} — {back}</li>".format_map(face)
        for face in escaped_faces
    )
    copy = {key: escape(value) for key, value in labels.items()}
    labels_attr = " data-vocab-labels='" + escape(json.dumps(labels)) + "'"
    css = (_ASSETS / "practice.css").read_text(encoding="utf-8")
    script = (_ASSETS / "practice.js").read_text(encoding="utf-8")
    context_attr = ""
    mode_attr = " data-vocab-review" if review_mode else ""
    saving = ""
    if event_context is not None:
        context_attr = " data-vocab-context='" + escape(json.dumps(event_context)) + "'"
        saving = (
            "<p role='status' data-vocab-save-status>{save_initial}</p>"
            "<button type='button' data-vocab-save-retry hidden>{save_retry}</button>"
        ).format_map(copy)
        script = (_ASSETS / "persistence.js").read_text(encoding="utf-8") + script
    status = copy["review" if review_mode else "browse"]
    return (
        "<section class='vocab-practice' data-vocab-practice" + mode_attr + context_attr
        + labels_attr + "><header class='vocab-heading'><p class='vocab-eyebrow'>"
        + copy["eyebrow"] + "</p><p class='vocab-status' data-vocab-status>"
        + f"{status}：1 / {len(faces)}</p></header>"
        + _faces_html(escaped_faces[0], copy)
        + _controls_html(copy, review_mode, event_context is not None)
        + saving + "<ol data-vocab-data hidden>" + rows + "</ol>"
        "<noscript><ol class='vocab-fallback'>" + no_script + "</ol></noscript></section>"
        "<style>" + css + "</style><script>" + script + "</script>"
    )


def _faces_html(first: dict, copy: dict) -> str:
    browse = (
        "<div class='vocab-face' data-vocab-browse-face>"
        "<button type='button' class='vocab-word' data-vocab-browse-front>"
        "{front}</button><p data-vocab-sub>{sub}</p>"
        "<p data-vocab-back class='vocab-concealed' aria-hidden='true'>{back}</p></div>"
    ).format_map(first)
    navigation = (
        "<div class='vocab-controls' data-vocab-browse-controls hidden>"
        "<button type='button' data-vocab-previous>{previous}</button>"
        "<button type='button' class='vocab-primary' data-vocab-browse-show>{show}</button>"
        "<button type='button' data-vocab-next>{next}</button></div>"
    ).format_map(copy)
    return browse + navigation + (
        "<div class='vocab-face' data-vocab-round-face hidden>"
        "<button type='button' class='vocab-word' data-vocab-reveal>"
        "{front}</button><p data-vocab-round-sub></p><p data-vocab-round-back></p></div>"
    ).format_map(first)


def _controls_html(copy: dict, review_mode: bool, records_actions: bool) -> str:
    remember = ""
    if records_actions or review_mode:
        remember = (
            "<button type='button' data-vocab-remember>{remember}</button>".format_map(copy)
        )
    restart = copy["restart_review" if review_mode else "restart_browse"]
    start = copy["review" if review_mode else "start"]
    hint = copy["review_hint" if review_mode else "browse_hint"]
    return (
        "<div class='vocab-controls' data-vocab-practice-controls hidden>"
        f"<button type='button' class='vocab-primary' data-vocab-show>{copy['show']}</button>"
        f"<button type='button' data-vocab-skip>{copy['skip']}</button>{remember}"
        f"<button type='button' data-vocab-advance hidden>{copy['advance']}</button></div>"
        "<div data-vocab-summary hidden><p data-vocab-result></p>"
        "<div class='vocab-controls'><button type='button' data-vocab-repeat disabled>"
        f"{copy['repeat']}</button><button type='button' data-vocab-restart>{restart}</button>"
        "</div></div><div class='vocab-controls vocab-secondary'>"
        f"<button type='button' data-vocab-start disabled>{start}</button></div>"
        f"<p class='vocab-hint'>{hint}</p>"
    )
