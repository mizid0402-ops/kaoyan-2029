# M40 learning-record display scope

## Purpose

Classify existing M34 notes for M16 display. M34 keeps the original note and continues exposing it
as planning context; M40 stores a separate visibility choice and filters only the learning-record
display. It never infers a category from note text or changes a note, interpretation, diagnostic,
stage plan, or daily-content input.

## Public ports

```python
classify_note(workspace, note_id, scope) -> {"note_id": str, "scope": str}
load_note_scopes(workspace) -> dict[str, str]
visible_learning_notes(workspace, notes) -> list[Mapping]
```

The only accepted scopes are `study_record` and `planning_context`. Parameters are validated before
reading or writing. `classify_note` requires registered `state.learning_notes`, calls the public M34
`load_notes` port once to confirm that `note_id` currently exists, then writes only the visibility
classification. Missing notes are a contract error.

## Storage

Classifications live at
`<state.learning_notes>/visibility/scopes.json`:

```json
{
  "schema_version": 1,
  "scopes": {
    "<note_id>": "planning_context"
  }
}
```

The file has exactly the `schema_version` and `scopes` fields. The version is integer 1 (boolean is
not accepted); `scopes` maps non-empty note IDs to one of the two scope strings. Invalid JSON,
unknown fields, or invalid entries fail closed. M34 permits this reserved directory and does not
read or write its contents. Updates use
`ky.file_io.atomic.replace_bytes`. No registration or missing scope file reads as an empty mapping;
classification without registration fails with `ContractError`.

## Display behavior

`visible_learning_notes` retains notes whose scope is `study_record`. An unclassified note defaults
to `study_record`. A `planning_context` note remains in M34 `load_notes` and all M34 planning input,
but is omitted from the M16 `/learning` display. With no registered learning-note directory, the
read-only filter returns the notes it was given.

M16 applies the filter only when rendering notes. Forms, date selection, source text, and M34
planning context continue through their existing ports. M35/M37 references by `note_id` remain
valid because M34 records are not changed or moved.

## Contract tests

`py -3.12 -m unittest tests.contract.test_learning_record_scope`

The tests cover unchanged source bytes, hidden planning context in the visible list, visible study
feedback, M16 rendering, missing registration, invalid scope input, and fail-closed invalid JSON.
