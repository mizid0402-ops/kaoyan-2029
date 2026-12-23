"""M39 browser-only vocabulary practice; see contracts/vocabulary_practice.md.

Public ports: validate_vocabulary_cards, render_vocabulary_practice, render_card_practice.
"""

from .port import render_card_practice, render_vocabulary_practice, validate_vocabulary_cards

__all__ = ["render_card_practice", "render_vocabulary_practice", "validate_vocabulary_cards"]
