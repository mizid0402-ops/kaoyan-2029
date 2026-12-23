"""M0 workspace registry loader (``contracts/workspace.md`` §2.6 and §4).

Public interfaces are :func:`load_workspace`, :func:`workspace_from_bytes`, :func:`find_workspace`,
:class:`Workspace`, :class:`SubjectProfile` (including aliases), :class:`CardSource`,
:class:`ConceptCardSource`,
:meth:`Workspace.require`, and
:meth:`Workspace.write_target`. Registered inputs are checked for existence
and containment lazily by :meth:`Workspace.require`; writers use
:meth:`Workspace.write_target` for registered write destinations.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Mapping

import yaml

from ky.models import (
    ContractError,
    _reject_unknown_keys,
    _require_mapping,
    _StrictSafeLoader,
)

WORKSPACE_FILENAME = "kaoyan.workspace.yaml"
WORKSPACE_ENV = "KY_WORKSPACE"

_ROOT_KEYS = frozenset(
    {
        "schema_version", "subjects", "reference", "supplementary", "materials",
        "products", "settings", "state", "staging", "projection",
    }
)
_REFERENCE_KEYS = frozenset(
    {"knowledge_trees", "syllabus_versions", "exam_indexes", "paper_shapes",
     "timetable_schools", "topic_weights", "weight_batches", "vocabulary_db", "ledger",
     "module_catalog", "lesson_block_library", "card_sources"}
)
_SUPPLEMENTARY_KEYS = frozenset({"kind", "subject", "description", "files"})
_MATERIALS_KEYS = frozenset({"raw_root"})
# The ``daily_*`` / ``site_*`` / ``question_*`` keys are M47's external scripts
# (contracts/daily_run.md); ``question_ai_command`` is the M50-A2 question-supply step;
# ``notify_script`` is the M52 run-notice script (contracts/run_notify.md).
_SETTINGS_KEYS = frozenset(
    {"exam_config", "pacing", "daily_ai_command", "question_ai_command", "site_pull_script",
     "site_release_script", "notify_script", "lesson_figure_command", "preferences",
     "ai_draft_profiles"}
)
_STATE_KEYS = frozenset(
    {"review_queue", "plans", "availability", "routes", "timetable", "question_bank",
     "learning_notes", "diagnostics", "daily_learning_content", "initial_stage",
     "vocabulary_review", "stage_outlines", "timetable_changes", "site_releases",
     "slider_plans", "lesson_figures", "stage_lesson_layouts", "content_sequences",
     "unit_landings", "learner_profile", "stage_calendar", "daily_lessons", "daily_reviews",
     "card_batches"}
)
_VIEW_ROLES = {
    "cross_year_tree": (frozenset({"tree", "agreement"}), frozenset()),
    "textbook_tree": (frozenset({"tree"}), frozenset({"mapping"})),
}
_TREE_GRAMMARS = frozenset({"numbered_chapters", "named_chapters", "flat"})
_SUBJECT_FEATURES = frozenset({"vocabulary", "weighted_mastery"})
_QUESTION_SOURCES = frozenset({"full_exam", "partial_recall", "textbook_only"})
_SYLLABUS_VERSION_RE = re.compile(r"^[0-9]{4}$")
_SUBJECT_RE = re.compile(r"^[a-z][a-z0-9]*$")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class SupplementaryView:
    name: str
    kind: str
    subject: str
    description: str
    files: Mapping[str, Path]


@dataclass(frozen=True)
class SubjectProfile:
    name: str
    tree_grammar: str | None
    domain_segment: bool
    features: tuple[str, ...]
    study_mode: str = "lesson"
    cards: str | None = None
    lesson_blocks: tuple[str, ...] | None = None
    question_source: str = "full_exam"
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyllabusVersions:
    versions: Mapping[str, Path]
    mappings: tuple[Path, ...]


@dataclass(frozen=True)
class CardSource:
    path: Path
    resource_prefix: str
    source_tier: str
    legacy_delivery: bool

@dataclass(frozen=True)
class ConceptCardSource:
    path: Path


@dataclass(frozen=True)
class Workspace:
    source: Path
    root: Path
    sha256: str
    subjects: tuple[str, ...]
    subject_profiles: Mapping[str, SubjectProfile]
    knowledge_trees: Mapping[str, Path]
    syllabus_versions: Mapping[str, SyllabusVersions]
    exam_indexes: Mapping[str, tuple[Path, ...]]
    paper_shapes: Mapping[str, Path]
    timetable_schools: Mapping[str, Path]
    topic_weights: Path | None
    weight_batches: Path | None
    vocabulary_db: Path | None
    ledger: Path
    supplementary: Mapping[str, SupplementaryView]
    raw_root: Path
    products: Mapping[str, Path]
    exam_config: Path | None
    pacing: Path | None
    review_queue: Path
    plans: Path
    availability: Path | None
    routes: Path | None
    timetable: Path | None
    question_bank: Path | None
    staging: Path
    projection: Path
    local_sha256: str | None
    learning_notes: Path | None = None
    diagnostics: Path | None = None
    daily_learning_content: Path | None = None
    initial_stage: Path | None = None
    module_catalog: Path | None = None
    vocabulary_review: Path | None = None
    stage_outlines: Path | None = None
    timetable_changes: Path | None = None
    site_releases: Path | None = None
    slider_plans: Path | None = None
    lesson_figures: Path | None = None
    daily_ai_command: Path | None = None
    site_pull_script: Path | None = None
    site_release_script: Path | None = None
    question_ai_command: Path | None = None
    lesson_figure_command: Path | None = None
    notify_script: Path | None = None
    lesson_block_library: Path | None = None
    stage_lesson_layouts: Path | None = None
    card_sources: Mapping[str, Mapping[str, CardSource | ConceptCardSource]] = field(
        default_factory=dict)
    preferences: Path | None = None
    content_sequences: Path | None = None
    unit_landings: Path | None = None
    stage_calendar: Path | None = None
    daily_lessons: Path | None = None
    daily_reviews: Path | None = None
    ai_draft_profiles: Path | None = None
    card_batches: Path | None = None
    learner_profile: Path | None = None

    def effective_version(self, subject: str) -> str | None:
        """Return the registered version matching the subject's effective tree."""
        registered = self.syllabus_versions.get(subject)
        effective = self.knowledge_trees.get(subject)
        if registered is None or effective is None:
            return None
        return next(
            (version for version, path in registered.versions.items() if path == effective),
            None,
        )

    def _single_paths(self) -> dict[str, Path]:
        result = {
            "reference.ledger": self.ledger,
            "materials.raw_root": self.raw_root,
        }
        if self.topic_weights is not None:
            result["reference.topic_weights"] = self.topic_weights
        if self.vocabulary_db is not None:
            result["reference.vocabulary_db"] = self.vocabulary_db
        if self.weight_batches is not None:
            result["reference.weight_batches"] = self.weight_batches
        if self.exam_config is not None:
            result["settings.exam_config"] = self.exam_config
        if self.module_catalog is not None:
            result["reference.module_catalog"] = self.module_catalog
        if self.lesson_block_library is not None:
            result["reference.lesson_block_library"] = self.lesson_block_library
        if self.pacing is not None:
            result["settings.pacing"] = self.pacing
        if self.preferences is not None:
            result["settings.preferences"] = self.preferences
        if self.ai_draft_profiles is not None:
            result["settings.ai_draft_profiles"] = self.ai_draft_profiles
        if self.daily_ai_command is not None:
            result["settings.daily_ai_command"] = self.daily_ai_command
        if self.question_ai_command is not None:
            result["settings.question_ai_command"] = self.question_ai_command
        if self.lesson_figure_command is not None:
            result["settings.lesson_figure_command"] = self.lesson_figure_command
        if self.notify_script is not None:
            result["settings.notify_script"] = self.notify_script
        if self.site_pull_script is not None:
            result["settings.site_pull_script"] = self.site_pull_script
        if self.site_release_script is not None:
            result["settings.site_release_script"] = self.site_release_script
        # ``state.site_releases`` is the one state.* read target (spec section 2.1): M45
        # prepare only reads published packages, so it is require()-able like a reference.
        if self.site_releases is not None:
            result["state.site_releases"] = self.site_releases
        # state.*, staging and projection are write targets (spec section 4): their writers
        # create them, so they are deliberately not require()-able.
        result.update(
            {
                f"reference.knowledge_trees.{key}": value
                for key, value in self.knowledge_trees.items()
            }
        )
        result.update(
            {
                f"reference.syllabus_versions.{subject}.versions.{version}": path
                for subject, record in self.syllabus_versions.items()
                for version, path in record.versions.items()
            }
        )
        result.update(
            {
                f"reference.paper_shapes.{key}": value
                for key, value in self.paper_shapes.items()
            }
        )
        result.update(
            {
                f"reference.timetable_schools.{key}": value
                for key, value in self.timetable_schools.items()
            }
        )
        result.update({f"products.{key}": value for key, value in self.products.items()})
        result.update({
            f"reference.card_sources.{subject}.{format_id}.path": source.path
            for subject, formats in self.card_sources.items()
            for format_id, source in formats.items()
        })
        result.update(
            {
                f"supplementary.{name}.files.{role}": value
                for name, view in self.supplementary.items()
                for role, value in view.files.items()
            }
        )
        return result

    def _check_required_path(self, key: str, path: Path, *, is_dir: bool) -> Path:
        expected = "directory" if is_dir else "file"
        if not path.exists():
            raise ContractError(f"registered {expected} does not exist: {path}", key)
        if is_dir and not path.is_dir():
            raise ContractError("expected a directory", key)
        if not is_dir and not path.is_file():
            raise ContractError("expected a file", key)
        try:
            real_path = path.resolve(strict=True)
            real_root = self.root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(f"cannot resolve registered path: {exc}", key) from exc
        try:
            real_path.relative_to(real_root)
        except ValueError as exc:
            raise ContractError("resolves outside the workspace", key) from exc
        return path

    def require(self, key: str) -> Path:
        """Return one registered path after checking type and workspace bounds."""
        path = self._single_paths().get(key)
        if path is None:
            if self._registered_path_list(key) is not None:
                raise ContractError("field is a path list; use require_all", key)
            raise ContractError("not registered", key)
        is_dir = key == "materials.raw_root"
        is_dir = is_dir or key.startswith("products.")
        is_dir = is_dir or key == "state.site_releases"
        return self._check_required_path(key, path, is_dir=is_dir)

    def write_target(self, key: str) -> Path:
        """Return a registered write destination after checking workspace bounds.

        Unlike :meth:`require`, the destination need not exist and is not created.
        Resolving with ``strict=False`` still follows existing links and junctions.
        """
        paths = {
            "state.review_queue": self.review_queue,
            "state.plans": self.plans,
            "state.availability": self.availability,
            "state.routes": self.routes,
            "state.timetable": self.timetable,
            "state.question_bank": self.question_bank,
            "state.learning_notes": self.learning_notes,
            "state.diagnostics": self.diagnostics,
            "state.daily_learning_content": self.daily_learning_content,
            "state.initial_stage": self.initial_stage,
            "state.vocabulary_review": self.vocabulary_review,
            "state.stage_outlines": self.stage_outlines,
            "state.timetable_changes": self.timetable_changes,
            "state.slider_plans": self.slider_plans,
            "state.content_sequences": self.content_sequences,
            "state.stage_calendar": self.stage_calendar,
            "state.daily_lessons": self.daily_lessons,
            "state.daily_reviews": self.daily_reviews,
            "state.card_batches": self.card_batches,
            "state.stage_lesson_layouts": self.stage_lesson_layouts,
            "state.lesson_figures": self.lesson_figures,
            "state.unit_landings": self.unit_landings,
            "state.learner_profile": self.learner_profile,
            "staging": self.staging,
            "projection": self.projection,
        }
        path = paths.get(key)
        if path is None:
            raise ContractError("not registered", key)
        directory_keys = {
            "state.review_queue", "state.plans", "state.routes", "state.question_bank",
            "state.learning_notes", "state.diagnostics", "state.daily_learning_content",
            "state.initial_stage", "state.vocabulary_review", "state.stage_outlines",
            "state.timetable_changes", "state.slider_plans", "state.lesson_figures",
            "state.stage_lesson_layouts", "state.content_sequences", "state.unit_landings",
            "state.learner_profile",
            "state.stage_calendar", "state.daily_lessons", "state.daily_reviews",
            "state.card_batches",
            "staging",
        }
        file_keys = {"state.availability", "state.timetable", "projection"}
        try:
            real_path = path.resolve(strict=False)
            real_root = self.root.resolve(strict=True)
            real_path.relative_to(real_root)
        except ValueError as exc:
            raise ContractError("resolves outside the workspace", key) from exc
        except (OSError, RuntimeError) as exc:
            raise ContractError(f"cannot resolve registered path: {exc}", key) from exc
        if path.exists():
            if key in directory_keys and not path.is_dir():
                raise ContractError("expected a directory", key)
            if key in file_keys and not path.is_file():
                raise ContractError("expected a file", key)
        return path

    def require_all(self, key: str) -> tuple[Path, ...]:
        """Return a registered path list only after every entry passes checks."""
        paths = self._registered_path_list(key)
        if paths is None:
            if key in self._single_paths():
                raise ContractError("field is not a path list", key)
            raise ContractError("not registered", key)
        # Build a tuple only after checking each file; no partial result escapes.
        return tuple(
            self._check_required_path(key, path, is_dir=False)
            for path in paths
        )

    def _registered_path_list(self, key: str) -> tuple[Path, ...] | None:
        exam_prefix = "reference.exam_indexes."
        if key.startswith(exam_prefix):
            return self.exam_indexes.get(key[len(exam_prefix) :])
        version_prefix = "reference.syllabus_versions."
        if key.startswith(version_prefix) and key.endswith(".mappings"):
            subject = key[len(version_prefix) : -len(".mappings")]
            registered = self.syllabus_versions.get(subject)
            return None if registered is None else registered.mappings
        return None


def _absolute(path: str | Path, *, cwd: Path | None = None) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = (cwd or Path.cwd()) / candidate
    # Normalize ``.`` and ``..`` lexically without following symlinks.
    return Path(os.path.normpath(str(candidate.absolute())))


def _select_workspace(
    start: Path | None, explicit: str | Path | None
) -> tuple[Path, str]:
    if explicit is not None:
        source = _absolute(explicit)
        label = "--workspace"
        if not source.is_file():
            raise ContractError(f"{label} workspace file does not exist: {source}", label)
        return source, label

    env_value = os.environ.get(WORKSPACE_ENV)
    if env_value:
        source = _absolute(env_value)
        label = WORKSPACE_ENV
        if not source.is_file():
            raise ContractError(f"{label} workspace file does not exist: {source}", label)
        return source, label

    origin = _absolute(start if start is not None else Path.cwd())
    current = origin.parent if origin.is_file() else origin
    for directory in (current, *current.parents):
        candidate = directory / WORKSPACE_FILENAME
        if candidate.is_file():
            return candidate.absolute(), "upward search"
    raise ContractError(
        f"{WORKSPACE_FILENAME} not found (searched upward from {origin}; "
        f"set --workspace or {WORKSPACE_ENV})"
    )


def find_workspace(start: Path | None = None, *, explicit: str | Path | None = None) -> Path:
    """Find the workspace registry using explicit, environment, then upward search."""
    return _select_workspace(start, explicit)[0]


def _mapping(value: object, path: str) -> Mapping[str, object]:
    result = _require_mapping(value, path)
    if any(not isinstance(key, str) for key in result):
        raise ContractError("mapping keys must be strings", path)
    return result


def _required(node: Mapping[str, object], key: str, path: str) -> object:
    if key not in node:
        field = f"{path}.{key}" if path else key
        raise ContractError("required field is missing", field)
    return node[key]


def _string(value: object, path: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str) or (nonempty and not value):
        raise ContractError(
            "expected a non-empty string" if nonempty else "expected a string", path
        )
    return value


def _registered_path(value: object, field: str, root: Path) -> Path:
    raw = _string(value, field)
    segments = raw.split("/")
    if (
        "\\" in raw
        or raw.startswith("/")
        or ":" in raw
        or any(segment in {"", ".", ".."} for segment in segments)
    ):
        raise ContractError("invalid registered path", field)
    return root.joinpath(*PurePosixPath(raw).parts)


def _path_mapping(
    value: object,
    field: str,
    root: Path,
    allowed_keys: frozenset[str] | None = None,
) -> Mapping[str, Path]:
    raw = _mapping(value, field)
    if allowed_keys is not None:
        _reject_unknown_keys(raw, allowed_keys, field)
    return MappingProxyType(
        {key: _registered_path(path, f"{field}.{key}", root) for key, path in raw.items()}
    )


def _name(value: object, field: str) -> str:
    name = _string(value, field)
    if not _NAME_RE.fullmatch(name):
        raise ContractError("invalid identifier", field)
    return name


def _reject_duplicate_keys(node: yaml.Node, path: str, _visited: set[int] | None = None) -> None:
    """Walk the composed node tree and report a repeated mapping key at its real dotted path.

    Working on nodes (which keep every key, unlike the constructed dict) gives the exact field
    path for quoted keys, flow mappings and nested levels alike -- no text re-parsing.

    An alias makes the node graph share (or cycle back to) a node; each node is checked once,
    so a self-referencing alias cannot recurse forever. The structural checks that run
    afterwards reject such a document as an unknown or mistyped field.
    """
    visited = set() if _visited is None else _visited
    if id(node) in visited:
        return
    visited.add(id(node))
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key_node, value_node in node.value:
            key = key_node.value if isinstance(key_node, yaml.ScalarNode) else None
            child = (f"{path}.{key}" if path else str(key)) if key is not None else path
            if key is not None:
                if key in seen:
                    raise ContractError(
                        f"duplicate YAML field (line {key_node.start_mark.line + 1})", child
                    )
                seen.add(key)
            _reject_duplicate_keys(value_node, child, visited)
    elif isinstance(node, yaml.SequenceNode):
        for index, item in enumerate(node.value):
            _reject_duplicate_keys(item, f"{path}[{index}]", visited)


def _parse_registry(raw_bytes: bytes) -> object:
    """Parse exactly the bytes that were hashed (spec section 5): one read, one version."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError(f"registry is not valid UTF-8: {exc}", "") from exc
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        raise ContractError(f"invalid YAML: {exc}", "") from exc
    if node is not None:
        _reject_duplicate_keys(node, "")
    return yaml.load(text, Loader=_StrictSafeLoader)


def _parse_syllabus_versions(
    reference: Mapping[str, object],
    subject_set: set[str],
    knowledge_trees: Mapping[str, Path],
    root: Path,
) -> Mapping[str, SyllabusVersions]:
    raw_syllabus = _mapping(
        reference.get("syllabus_versions", {}), "reference.syllabus_versions"
    )
    records: dict[str, SyllabusVersions] = {}
    for subject, raw_record in raw_syllabus.items():
        field = f"reference.syllabus_versions.{subject}"
        if subject not in subject_set:
            raise ContractError("subject is not declared", field)
        record = _mapping(raw_record, field)
        _reject_unknown_keys(record, frozenset({"versions", "mappings"}), field)
        versions_value = _required(record, "versions", field)
        if not isinstance(versions_value, Mapping):
            raise ContractError("expected a mapping", f"{field}.versions")
        if not versions_value:
            raise ContractError("at least one version is required", f"{field}.versions")
        versions = _parse_version_paths(versions_value, field, root)
        effective = knowledge_trees.get(subject)
        if effective is None or effective not in versions.values():
            raise ContractError(
                "effective tree path must match one registered version",
                f"reference.knowledge_trees.{subject}",
            )
        mappings = _parse_mapping_paths(record.get("mappings", []), field, root)
        records[subject] = SyllabusVersions(MappingProxyType(versions), mappings)
    return MappingProxyType(records)


def _parse_version_paths(
    values: Mapping[object, object], field: str, root: Path
) -> dict[str, Path]:
    versions: dict[str, Path] = {}
    for label, value in values.items():
        version_field = f"{field}.versions.{label}"
        if not isinstance(label, str) or not _SYLLABUS_VERSION_RE.fullmatch(label):
            raise ContractError("version label must be a four-digit string", version_field)
        path = _registered_path(value, version_field, root)
        if path in versions.values():
            raise ContractError("version tree path is already registered", version_field)
        versions[label] = path
    return versions


def _parse_mapping_paths(value: object, field: str, root: Path) -> tuple[Path, ...]:
    mappings_field = f"{field}.mappings"
    if not isinstance(value, list):
        raise ContractError("expected a list", mappings_field)
    return tuple(
        _registered_path(item, f"{mappings_field}[{index}]", root)
        for index, item in enumerate(value)
    )


def _parse_subjects(
    doc: Mapping[str, object],
) -> tuple[tuple[str, ...], dict[str, SubjectProfile], set[str]]:
    raw_subjects = _mapping(_required(doc, "subjects", ""), "subjects")
    if not raw_subjects:
        raise ContractError("at least one subject is required", "subjects")
    subjects: list[str] = []
    profiles: dict[str, SubjectProfile] = {}
    for subject, raw_profile in raw_subjects.items():
        field = f"subjects.{subject}"
        if not _SUBJECT_RE.fullmatch(subject):
            raise ContractError("invalid subject identifier", field)
        profile = _mapping(raw_profile, field)
        _reject_unknown_keys(
            profile,
            frozenset({"name", "tree_grammar", "domain_segment", "features",
                       "study_mode", "cards", "lesson_blocks", "question_source", "aliases"}),
            field,
        )
        name = _string(_required(profile, "name", field), f"{field}.name")
        grammar = None
        if "tree_grammar" in profile:
            grammar = _string(profile["tree_grammar"], f"{field}.tree_grammar")
            if grammar not in _TREE_GRAMMARS:
                raise ContractError("unknown tree grammar", f"{field}.tree_grammar")
        domain_segment = profile.get("domain_segment", False)
        if not isinstance(domain_segment, bool):
            raise ContractError("expected a boolean", f"{field}.domain_segment")
        raw_features = profile.get("features", [])
        if not isinstance(raw_features, list):
            raise ContractError("expected a list", f"{field}.features")
        features: list[str] = []
        for index, raw_feature in enumerate(raw_features):
            feature = _string(raw_feature, f"{field}.features[{index}]")
            if feature not in _SUBJECT_FEATURES:
                raise ContractError("unknown subject feature", f"{field}.features[{index}]")
            if feature in features:
                raise ContractError("duplicate subject feature", f"{field}.features[{index}]")
            features.append(feature)
        study_mode, cards = _parse_study_mode(profile, features, field)
        lesson_blocks = (_parse_lesson_blocks(profile["lesson_blocks"], f"{field}.lesson_blocks")
                         if "lesson_blocks" in profile else None)
        question_source = _string(
            profile.get("question_source", "full_exam"), f"{field}.question_source", nonempty=False,
        )
        if question_source not in _QUESTION_SOURCES:
            raise ContractError("unknown question source", f"{field}.question_source")
        subjects.append(subject)
        profiles[subject] = SubjectProfile(
            name, grammar, domain_segment, tuple(features), study_mode, cards, lesson_blocks,
            question_source=question_source,
            aliases=_parse_aliases(profile.get("aliases", []), f"{field}.aliases"),
        )
    subject_tuple = tuple(subjects)
    return subject_tuple, profiles, set(subject_tuple)


def _parse_aliases(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ContractError("expected a list", field)
    aliases = []
    for index, item in enumerate(value):
        path = f"{field}[{index}]"
        alias = _string(item, path)
        if not alias.strip():
            raise ContractError("expected a non-empty string", path)
        aliases.append(alias)
    return tuple(aliases)


def _parse_lesson_blocks(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ContractError("expected a non-empty list", field)
    identifiers: list[str] = []
    for index, item in enumerate(value):
        path = f"{field}[{index}]"
        identifier = _string(item, path)
        if not identifier.strip():
            raise ContractError("expected a non-empty string", path)
        if identifier in identifiers:
            raise ContractError("duplicate lesson block", path)
        identifiers.append(identifier)
    return tuple(identifiers)


def _parse_study_mode(
    profile: Mapping[str, object], features: list[str], field: str,
) -> tuple[str, str | None]:
    study_mode = profile.get("study_mode", "lesson")
    if study_mode == "lesson":
        if "cards" in profile:
            raise ContractError("cards require study_mode: cards", f"{field}.cards")
        return "lesson", None
    if study_mode != "cards":
        raise ContractError("unknown study mode", f"{field}.study_mode")
    cards = _required(profile, "cards", field)
    if cards == "concept":
        raise ContractError("card kind not implemented yet", f"{field}.cards")
    if cards != "vocabulary":
        raise ContractError("unknown card kind", f"{field}.cards")
    if "vocabulary" not in features:
        raise ContractError("vocabulary cards require vocabulary feature", f"{field}.cards")
    return "cards", "vocabulary"


def _parse_knowledge_trees(
    reference: Mapping[str, object],
    subject_set: set[str],
    profiles: Mapping[str, SubjectProfile],
    root: Path,
) -> Mapping[str, Path]:
    knowledge_raw = _mapping(
        _required(reference, "knowledge_trees", "reference"),
        "reference.knowledge_trees",
    )
    knowledge_trees = _path_mapping(knowledge_raw, "reference.knowledge_trees", root)
    for subject in knowledge_trees:
        if subject not in subject_set:
            raise ContractError("subject is not declared", f"reference.knowledge_trees.{subject}")
        if profiles[subject].tree_grammar is None:
            raise ContractError(
                "tree grammar is required for a registered tree",
                f"subjects.{subject}.tree_grammar",
            )
    return knowledge_trees


def _parse_exam_indexes(
    reference: Mapping[str, object], subject_set: set[str], root: Path
) -> Mapping[str, tuple[Path, ...]]:
    exam_raw = _mapping(
        _required(reference, "exam_indexes", "reference"), "reference.exam_indexes"
    )
    exam_indexes: dict[str, tuple[Path, ...]] = {}
    seen_paths: set[str] = set()
    for subject, values in exam_raw.items():
        field = f"reference.exam_indexes.{subject}"
        if subject not in subject_set:
            raise ContractError("subject is not declared", field)
        if not isinstance(values, list):
            raise ContractError("expected a list", field)
        if not values:
            raise ContractError("path list must not be empty", field)
        parsed: list[Path] = []
        for index, value in enumerate(values):
            item_field = f"{field}[{index}]"
            resolved = _registered_path(value, item_field, root)
            # Preserve case-insensitive duplicate detection on Windows.
            normalized = os.path.normcase(str(value))
            if normalized in seen_paths:
                raise ContractError("path is registered more than once", item_field)
            seen_paths.add(normalized)
            parsed.append(resolved)
        exam_indexes[subject] = tuple(parsed)
    return MappingProxyType(exam_indexes)


def _parse_paper_shapes(
    reference: Mapping[str, object], subject_set: set[str], root: Path
) -> Mapping[str, Path]:
    paper_shapes = _path_mapping(
        reference.get("paper_shapes", {}), "reference.paper_shapes", root
    )
    for subject in paper_shapes:
        if subject not in subject_set:
            raise ContractError("subject is not declared", f"reference.paper_shapes.{subject}")
    return paper_shapes


def _parse_reference_paths(
    reference: Mapping[str, object], root: Path, features: set[str]
) -> dict[str, Path | None]:
    paths: dict[str, Path | None] = {}
    for key, required in (
        ("topic_weights", "weighted_mastery" in features),
        ("weight_batches", False),
        ("vocabulary_db", "vocabulary" in features),
        ("ledger", True),
    ):
        paths[key] = (
            _registered_path(_required(reference, key, "reference"), f"reference.{key}", root)
            if required or key in reference else None
        )
    return paths


def _parse_timetable_schools(
    reference: Mapping[str, object], root: Path
) -> Mapping[str, Path]:
    raw = _mapping(reference.get("timetable_schools", {}), "reference.timetable_schools")
    schools: dict[str, Path] = {}
    for school_id, value in raw.items():
        field = f"reference.timetable_schools.{school_id}"
        _name(school_id, field)
        schools[school_id] = _registered_path(value, field, root)
    return MappingProxyType(schools)


def _parse_vocabulary_source(value: object, field: str, root: Path) -> CardSource:
    row = _mapping(value, field)
    _reject_unknown_keys(row, frozenset({"path", "resource_prefix", "source_tier",
                                         "legacy_delivery"}), field)
    prefix = _string(_required(row, "resource_prefix", field), f"{field}.resource_prefix")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", prefix):
        raise ContractError("invalid resource prefix", f"{field}.resource_prefix")
    legacy = row.get("legacy_delivery", False)
    if type(legacy) is not bool:
        raise ContractError("expected a boolean", f"{field}.legacy_delivery")
    tier = _string(_required(row, "source_tier", field), f"{field}.source_tier")
    if not tier.strip():
        raise ContractError("expected a non-empty string", f"{field}.source_tier")
    return CardSource(
        path=_registered_path(_required(row, "path", field), f"{field}.path", root),
        resource_prefix=prefix,
        source_tier=tier,
        legacy_delivery=legacy,
    )


def _parse_card_sources(
    value: object, profiles: Mapping[str, SubjectProfile], root: Path,
) -> Mapping[str, Mapping[str, CardSource | ConceptCardSource]]:
    field = "reference.card_sources"
    sources: dict[str, Mapping[str, CardSource | ConceptCardSource]] = {}
    prefixes: set[str] = set()
    has_legacy = False
    for subject, formats in _mapping(value, field).items():
        label = f"{field}.{subject}"
        if subject not in profiles:
            raise ContractError("expected a registered subject", label)
        by_format: dict[str, CardSource | ConceptCardSource] = {}
        for format_id, row in _mapping(formats, label).items():
            path = f"{label}.{format_id}"
            # P4c1-1: concept sources do not depend on a subject feature or lesson layout.
            if format_id == "concept_v1":
                fields = _mapping(row, path)
                _reject_unknown_keys(fields, frozenset({"path"}), path)
                registered = _registered_path(_required(fields, "path", path), f"{path}.path", root)
                by_format[format_id] = ConceptCardSource(registered)
                continue
            if format_id != "vocabulary_v1":
                raise ContractError("unsupported card source format", path)
            if "vocabulary" not in profiles[subject].features:
                raise ContractError("expected a registered vocabulary subject", label)
            source = _parse_vocabulary_source(row, path, root)
            if source.resource_prefix in prefixes:
                raise ContractError("duplicate resource prefix", f"{path}.resource_prefix")
            if source.legacy_delivery and has_legacy:
                raise ContractError("legacy delivery already assigned", f"{path}.legacy_delivery")
            prefixes.add(source.resource_prefix)
            has_legacy = has_legacy or source.legacy_delivery
            by_format[format_id] = source
        sources[subject] = MappingProxyType(by_format)
    return MappingProxyType(sources)


def _parse_reference(
    doc: Mapping[str, object],
    subject_set: set[str],
    profiles: Mapping[str, SubjectProfile],
    root: Path,
) -> dict[str, object]:
    reference = _mapping(_required(doc, "reference", ""), "reference")
    _reject_unknown_keys(reference, _REFERENCE_KEYS, "reference")
    knowledge_trees = _parse_knowledge_trees(reference, subject_set, profiles, root)
    syllabus_versions = _parse_syllabus_versions(
        reference, subject_set, knowledge_trees, root
    )
    exam_indexes = _parse_exam_indexes(reference, subject_set, root)
    paper_shapes = _parse_paper_shapes(reference, subject_set, root)
    features = {feature for profile in profiles.values() for feature in profile.features}
    paths = _parse_reference_paths(reference, root, features)
    return {
        "knowledge_trees": knowledge_trees,
        "syllabus_versions": syllabus_versions,
        "exam_indexes": exam_indexes,
        "paper_shapes": paper_shapes,
        "card_sources": _parse_card_sources(reference.get("card_sources", {}), profiles, root),
        "timetable_schools": _parse_timetable_schools(reference, root),
        "module_catalog": (
            _registered_path(reference["module_catalog"], "reference.module_catalog", root)
            if "module_catalog" in reference else None
        ),
        "lesson_block_library": (
            _registered_path(reference["lesson_block_library"],
                             "reference.lesson_block_library", root)
            if "lesson_block_library" in reference else None
        ),
        **paths,
    }


def _parse_supplementary(
    doc: Mapping[str, object], subject_set: set[str], root: Path
) -> Mapping[str, SupplementaryView]:
    supplementary_node = _mapping(doc.get("supplementary", {}), "supplementary")
    supplementary: dict[str, SupplementaryView] = {}
    for raw_name, raw_view in supplementary_node.items():
        name = _name(raw_name, f"supplementary.{raw_name}")
        field = f"supplementary.{name}"
        view = _mapping(raw_view, field)
        _reject_unknown_keys(view, _SUPPLEMENTARY_KEYS, field)
        kind = _string(_required(view, "kind", field), f"{field}.kind")
        if kind not in _VIEW_ROLES:
            raise ContractError("unknown supplementary kind", f"{field}.kind")
        subject = _string(_required(view, "subject", field), f"{field}.subject")
        if subject not in subject_set:
            raise ContractError("subject is not declared", f"{field}.subject")
        description = _string(_required(view, "description", field), f"{field}.description")
        files_field = f"{field}.files"
        files_raw = _mapping(_required(view, "files", field), files_field)
        required_roles, optional_roles = _VIEW_ROLES[kind]
        _reject_unknown_keys(files_raw, required_roles | optional_roles, files_field)
        missing_role = required_roles - set(files_raw)
        if missing_role:
            role = sorted(missing_role)[0]
            raise ContractError("required role is missing", f"{files_field}.{role}")
        files = _path_mapping(files_raw, files_field, root)
        supplementary[name] = SupplementaryView(name, kind, subject, description, files)
    return MappingProxyType(supplementary)


def _parse_materials(doc: Mapping[str, object], root: Path) -> Path:
    materials = _mapping(_required(doc, "materials", ""), "materials")
    _reject_unknown_keys(materials, _MATERIALS_KEYS, "materials")
    return _registered_path(
        _required(materials, "raw_root", "materials"), "materials.raw_root", root
    )


def _parse_products(doc: Mapping[str, object], root: Path) -> Mapping[str, Path]:
    products_raw = _mapping(doc.get("products", {}), "products")
    products: dict[str, Path] = {}
    for raw_name, value in products_raw.items():
        name = _name(raw_name, f"products.{raw_name}")
        products[name] = _registered_path(value, f"products.{name}", root)
    return MappingProxyType(products)


def _parse_settings(doc: Mapping[str, object], root: Path) -> dict[str, Path | None]:
    settings = _mapping(doc.get("settings", {}), "settings")
    _reject_unknown_keys(settings, _SETTINGS_KEYS, "settings")
    return {
        key: (_registered_path(settings[key], f"settings.{key}", root)
              if key in settings else None)
        for key in sorted(_SETTINGS_KEYS)
    }


def _parse_state(doc: Mapping[str, object], root: Path) -> dict[str, Path | None]:
    state = _mapping(_required(doc, "state", ""), "state")
    _reject_unknown_keys(state, _STATE_KEYS, "state")
    return {
        "review_queue": _registered_path(
            _required(state, "review_queue", "state"), "state.review_queue", root
        ),
        "plans": _registered_path(_required(state, "plans", "state"), "state.plans", root),
        "availability": (
            _registered_path(state["availability"], "state.availability", root)
            if "availability" in state
            else None
        ),
        "routes": (
            _registered_path(state["routes"], "state.routes", root)
            if "routes" in state
            else None
        ),
        "timetable": (
            _registered_path(state["timetable"], "state.timetable", root)
            if "timetable" in state
            else None
        ),
        "question_bank": (
            _registered_path(state["question_bank"], "state.question_bank", root)
            if "question_bank" in state
            else None
        ),
        "learning_notes": (
            _registered_path(state["learning_notes"], "state.learning_notes", root)
            if "learning_notes" in state else None
        ),
        "diagnostics": (
            _registered_path(state["diagnostics"], "state.diagnostics", root)
            if "diagnostics" in state else None
        ),
        "daily_learning_content": (
            _registered_path(state["daily_learning_content"], "state.daily_learning_content", root)
            if "daily_learning_content" in state else None
        ),
        "initial_stage": (
            _registered_path(state["initial_stage"], "state.initial_stage", root)
            if "initial_stage" in state else None
        ),
        "vocabulary_review": (
            _registered_path(state["vocabulary_review"], "state.vocabulary_review", root)
            if "vocabulary_review" in state else None
        ),
        "stage_outlines": (
            _registered_path(state["stage_outlines"], "state.stage_outlines", root)
            if "stage_outlines" in state else None
        ),
        "timetable_changes": (
            _registered_path(state["timetable_changes"], "state.timetable_changes", root)
            if "timetable_changes" in state else None
        ),
        "site_releases": (
            _registered_path(state["site_releases"], "state.site_releases", root)
            if "site_releases" in state else None
        ),
        "slider_plans": (
            _registered_path(state["slider_plans"], "state.slider_plans", root)
            if "slider_plans" in state else None
        ),
        "content_sequences": (
            _registered_path(state["content_sequences"], "state.content_sequences", root)
            if "content_sequences" in state else None
        ),
        "stage_calendar": (
            _registered_path(state["stage_calendar"], "state.stage_calendar", root)
            if "stage_calendar" in state else None
        ),
        "daily_lessons": (
            _registered_path(state["daily_lessons"], "state.daily_lessons", root)
            if "daily_lessons" in state else None
        ),
        "daily_reviews": (
            _registered_path(state["daily_reviews"], "state.daily_reviews", root)
            if "daily_reviews" in state else None
        ),
        "card_batches": (
            _registered_path(state["card_batches"], "state.card_batches", root)
            if "card_batches" in state else None
        ),
        "stage_lesson_layouts": (
            _registered_path(state["stage_lesson_layouts"], "state.stage_lesson_layouts", root)
            if "stage_lesson_layouts" in state else None
        ),
        "lesson_figures": (
            _registered_path(state["lesson_figures"], "state.lesson_figures", root)
            if "lesson_figures" in state else None
        ),
        "unit_landings": (
            _registered_path(state["unit_landings"], "state.unit_landings", root)
            if "unit_landings" in state else None
        ),
        "learner_profile": (
            _registered_path(state["learner_profile"], "state.learner_profile", root)
            if "learner_profile" in state else None
        ),
    }


def _parse_output_targets(doc: Mapping[str, object], root: Path) -> tuple[Path, Path]:
    staging = _registered_path(_required(doc, "staging", ""), "staging", root)
    projection = _registered_path(_required(doc, "projection", ""), "projection", root)
    return staging, projection


def _parse_document(raw: object, root: Path) -> dict[str, object]:
    doc = _mapping(raw, "")
    _reject_unknown_keys(doc, _ROOT_KEYS, "")
    version = _required(doc, "schema_version", "")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ContractError("expected an integer", "schema_version")
    if version != 2:
        raise ContractError(f"unsupported schema_version {version}", "schema_version")
    subjects, profiles, subject_set = _parse_subjects(doc)
    reference = _parse_reference(doc, subject_set, profiles, root)
    supplementary = _parse_supplementary(doc, subject_set, root)
    raw_root = _parse_materials(doc, root)
    products = _parse_products(doc, root)
    settings = _parse_settings(doc, root)
    state = _parse_state(doc, root)
    staging, projection = _parse_output_targets(doc, root)
    return {
        "subjects": subjects,
        "profiles": profiles,
        **reference,
        "supplementary": supplementary,
        "raw_root": raw_root,
        "products": products,
        **settings,
        **state,
        "staging": staging,
        "projection": projection,
    }


def _local_field(path: str) -> str:
    return f"local.{path}" if path else "local"


def _parse_local_path(value: object, field: str, root: Path) -> Path:
    try:
        return _registered_path(value, field, root)
    except ContractError as exc:
        raise ContractError(str(exc).split(": ", 1)[-1], _local_field(exc.path)) from exc


def _parse_local_mapping(value: object, field: str, root: Path) -> Mapping[str, Path]:
    try:
        raw = _mapping(value, field)
    except ContractError as exc:
        raise ContractError(str(exc).split(": ", 1)[-1], _local_field(exc.path)) from exc
    result: dict[str, Path] = {}
    for raw_key, path in raw.items():
        key_field = f"{field}.{raw_key}"
        try:
            key = _name(raw_key, key_field)
            result[key] = _registered_path(path, key_field, root)
        except ContractError as exc:
            raise ContractError(
                str(exc).split(": ", 1)[-1], _local_field(exc.path)
            ) from exc
    return MappingProxyType(result)


def _parse_local_document(
    raw: object, root: Path, main: Mapping[str, object]
) -> dict[str, object]:
    doc = _mapping(raw, "local")
    allowed_roots = frozenset({"schema_version", "reference", "settings", "state"})
    _reject_unknown_keys(doc, allowed_roots, "local")
    version = _required(doc, "schema_version", "local")
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise ContractError("expected schema_version 1", "local.schema_version")

    result: dict[str, object] = {}
    for section, allowed in (
        ("reference", frozenset({"timetable_schools"})),
        ("settings", _SETTINGS_KEYS),
        ("state", frozenset({"availability", "timetable", "question_bank",
                             "learning_notes", "diagnostics", "daily_learning_content",
                             "initial_stage", "vocabulary_review", "stage_outlines",
                             "timetable_changes", "site_releases", "slider_plans",
                             "lesson_figures", "stage_lesson_layouts", "content_sequences",
                             "unit_landings", "learner_profile", "stage_calendar",
                             "daily_lessons", "daily_reviews",
                             "card_batches"})),
    ):
        if section not in doc:
            continue
        values = _mapping(doc[section], f"local.{section}")
        _reject_unknown_keys(values, allowed, f"local.{section}")
        main_values = _mapping(main.get(section, {}), section)
        for key, value in values.items():
            field = f"{section}.{key}"
            if key in main_values:
                raise ContractError(
                    "local field is already registered", _local_field(field)
                )
            if section == "reference":
                result["timetable_schools"] = _parse_local_mapping(
                    value, field, root
                )
            else:
                result[key] = _parse_local_path(value, field, root)
    return result


def _read_local_overlay(
    source: Path, main: Mapping[str, object]
) -> tuple[bytes | None, dict[str, object]]:
    path = source.with_name("kaoyan.workspace.local.yaml")
    try:
        raw_bytes = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    except OSError as exc:
        raise ContractError(f"cannot read local workspace file: {exc}", "local") from exc
    try:
        raw = _parse_registry(raw_bytes)
    except ContractError as exc:
        raise ContractError(str(exc).split(": ", 1)[-1], _local_field(exc.path)) from exc
    except yaml.YAMLError as exc:
        raise ContractError(f"invalid YAML: {exc}", "local") from exc
    return raw_bytes, _parse_local_document(raw, source.parent, main)


def _workspace_from_parts(
    source: Path,
    raw_bytes: bytes,
    parts: Mapping[str, object],
    local_sha256: str | None = None,
) -> Workspace:
    return Workspace(
        source=source,
        root=source.parent,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        subjects=parts["subjects"],
        subject_profiles=MappingProxyType(parts["profiles"]),
        knowledge_trees=parts["knowledge_trees"],
        syllabus_versions=parts["syllabus_versions"],
        exam_indexes=parts["exam_indexes"],
        paper_shapes=parts["paper_shapes"],
        timetable_schools=parts["timetable_schools"],
        topic_weights=parts["topic_weights"],
        weight_batches=parts["weight_batches"],
        vocabulary_db=parts["vocabulary_db"],
        card_sources=parts["card_sources"],
        ledger=parts["ledger"],
        supplementary=parts["supplementary"],
        raw_root=parts["raw_root"],
        products=parts["products"],
        exam_config=parts["exam_config"],
        pacing=parts["pacing"],
        preferences=parts["preferences"],
        ai_draft_profiles=parts["ai_draft_profiles"],
        review_queue=parts["review_queue"],
        plans=parts["plans"],
        availability=parts["availability"],
        routes=parts["routes"],
        timetable=parts["timetable"],
        question_bank=parts["question_bank"],
        learning_notes=parts["learning_notes"],
        diagnostics=parts["diagnostics"],
        daily_learning_content=parts["daily_learning_content"],
        initial_stage=parts["initial_stage"],
        module_catalog=parts["module_catalog"],
        vocabulary_review=parts["vocabulary_review"],
        stage_outlines=parts["stage_outlines"],
        timetable_changes=parts["timetable_changes"],
        site_releases=parts["site_releases"],
        slider_plans=parts["slider_plans"],
        content_sequences=parts["content_sequences"],
        stage_calendar=parts["stage_calendar"],
        daily_lessons=parts["daily_lessons"],
        daily_reviews=parts["daily_reviews"],
        card_batches=parts["card_batches"],
        lesson_block_library=parts["lesson_block_library"],
        stage_lesson_layouts=parts["stage_lesson_layouts"],
        lesson_figures=parts["lesson_figures"],
        unit_landings=parts["unit_landings"],
        learner_profile=parts["learner_profile"],
        daily_ai_command=parts["daily_ai_command"],
        question_ai_command=parts["question_ai_command"],
        lesson_figure_command=parts["lesson_figure_command"],
        notify_script=parts["notify_script"],
        site_pull_script=parts["site_pull_script"],
        site_release_script=parts["site_release_script"],
        staging=parts["staging"],
        projection=parts["projection"],
        local_sha256=local_sha256,
    )


def _add_selection_context(exc: ContractError, source_label: str) -> ContractError:
    if source_label not in {"--workspace", WORKSPACE_ENV}:
        return exc
    message = str(exc)
    if exc.path and message.startswith(f"{exc.path}: "):
        message = message[len(exc.path) + 2 :]
    return ContractError(f"{message} (selected via {source_label})", exc.path)


def workspace_from_bytes(source: Path, raw_bytes: bytes) -> Workspace:
    """Validate registry bytes as if they were stored at ``source`` (§6.6).

    Paths resolve against ``source.parent`` and the local overlay next to ``source`` applies,
    so a planned registry edit is checked under the real root without being written.
    """
    raw = _parse_registry(raw_bytes)
    parts = _parse_document(raw, source.parent)
    local_bytes, local_parts = _read_local_overlay(source, _mapping(raw, ""))
    parts.update(local_parts)
    local_hash = hashlib.sha256(local_bytes).hexdigest() if local_bytes is not None else None
    return _workspace_from_parts(source, raw_bytes, parts, local_hash)


def load_workspace(path: str | Path | None = None) -> Workspace:
    """Load and validate a registry without touching any registered paths."""
    source, source_label = _select_workspace(None, path)
    try:
        try:
            raw_bytes = source.read_bytes()
        except OSError as exc:
            raise ContractError(f"cannot read workspace file: {exc}", source_label) from exc
        return workspace_from_bytes(source, raw_bytes)
    except ContractError as exc:
        contextual = _add_selection_context(exc, source_label)
        if contextual is exc:
            raise
        raise contextual from exc
