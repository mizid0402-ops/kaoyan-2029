"""M40 learning-record display classification; see ``contracts/learning_record_scope.md``.

Public interfaces: :func:`classify_note`, :func:`load_note_scopes`, and
:func:`visible_learning_notes`.
"""

from .port import classify_note, load_note_scopes, visible_learning_notes

__all__ = ["classify_note", "load_note_scopes", "visible_learning_notes"]
