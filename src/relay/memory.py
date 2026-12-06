"""Project-memory creation and explicit human review operations."""

from datetime import datetime, timezone
import re
from dataclasses import dataclass
from itertools import combinations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from relay.models import (
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionScan,
    AssertionSupersession,
    Project,
    ProjectAssertion,
)


ASSERTION_KINDS = frozenset(
    {"decision", "constraint", "task", "failure", "claim", "question", "fact"}
)
ASSERTION_ORIGINS = frozenset({"user", "conversation", "repository", "test"})
REVIEW_STATES = frozenset({"accepted", "rejected"})
IMPLEMENTATION_STATES = frozenset(
    {"not_started", "in_progress", "claimed", "artifact_found", "implemented", "unknown"}
)
VALIDATION_STATES = frozenset({"not_run", "passed", "failed", "inconclusive"})

_EXTRACTION_RULES = (
    ("decision", re.compile(r"\b(?:we decided|decision:|agreed to|we will use|we'll use|let's use)\b", re.I)),
    ("constraint", re.compile(
        r"\b(?:must|must not|never|do not|don't|cannot|can't|required|requires|only if|always)\b"
        r"|\b(?:keep|preserve)\b.{0,120}\b(?:enabled|disabled|available|intact|in place|verified|secure)\b",
        re.I,
    )),
    ("task", re.compile(r"(?:\b(?:todo|next step|action item):|\b(?:need to|needs to|should implement)\b)", re.I)),
    ("failure", re.compile(
        r"\b(?:[a-z][a-z0-9_]*_(?:failed|error)|failed because|failure|error)(?::|\b)"
        r"|\b(?:does not work|didn't work|doesn't work|blocked by)\b",
        re.I,
    )),
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD = re.compile(r"[a-z0-9]+")
_META_TRIGGER_MENTION = re.compile(
    r"\b(?:prints?|mentions?|contains?|shows?)\b.{0,100}\b(?:phrase|label|example|literal)\b",
    re.I,
)
_EXPLICIT_STATEMENT_LEAD = re.compile(
    r"^(?:\b(?:we decided|decision:|agreed to|we will use|we'll use|let's use|"
    r"must|must not|never|do not|don't|cannot|can't|required|requires|only if|always|"
    r"need to|needs to|should implement)\b|\b(?:todo|next step|action item):)",
    re.I,
)
_CONFLICT_STOP_WORDS = frozenset(
    {"a", "an", "and", "are", "be", "been", "being", "but", "for", "from", "in", "is", "it", "of", "on", "or", "the", "this", "to", "with", "must", "should", "shall", "will", "can", "could", "remain", "stay"}
)
_POLARITY = {
    "enabled": 1, "enable": 1, "active": 1, "on": 1, "allow": 1, "allowed": 1,
    "include": 1, "included": 1, "use": 1, "always": 1, "required": 1, "accept": 1,
    "disabled": -1, "disable": -1, "inactive": -1, "off": -1, "deny": -1,
    "denied": -1, "exclude": -1, "excluded": -1, "never": -1, "prohibit": -1,
    "blocked": -1, "reject": -1,
}
_NEGATORS = frozenset({"not", "no", "without", "cannot", "cant", "dont"})
_MEMORY_KINDS_FOR_CONFLICTS = frozenset({"decision", "constraint", "fact", "claim"})
EXTRACTION_RULESET_VERSION = "heuristic-v2"


@dataclass(frozen=True)
class ConflictCandidate:
    first: ProjectAssertion
    second: ProjectAssertion
    shared_subject: tuple[str, ...]


def _conflict_signature(content: str) -> tuple[frozenset[str], int | None]:
    words = _WORD.findall(content.casefold().replace("'", ""))
    polarity_values = []
    subject = set()
    for index, word in enumerate(words):
        if word in _POLARITY:
            sign = _POLARITY[word]
            if any(item in _NEGATORS for item in words[max(0, index - 2):index]):
                sign *= -1
            polarity_values.append(sign)
        elif word not in _CONFLICT_STOP_WORDS and word not in _NEGATORS:
            subject.add(word)
    if len(set(polarity_values)) != 1:
        return frozenset(subject), None
    return frozenset(subject), polarity_values[0] if polarity_values else None


def create_assertion(
    session: Session,
    project: Project,
    *,
    kind: str,
    content: str,
    origin: str,
    evidence_message_id: str | None = None,
    evidence_ref: str | None = None,
) -> ProjectAssertion:
    cleaned = content.strip()
    if kind not in ASSERTION_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(sorted(ASSERTION_KINDS))}.")
    if origin not in ASSERTION_ORIGINS:
        raise ValueError(f"origin must be one of: {', '.join(sorted(ASSERTION_ORIGINS))}.")
    if not cleaned:
        raise ValueError("Memory text cannot be empty.")
    if len(cleaned) > 4000:
        raise ValueError("Memory text must be 4000 characters or less.")

    if evidence_message_id:
        belongs_to_project = session.scalar(
            select(ConversationMessage.id)
            .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(
                ConversationMessage.id == evidence_message_id,
                ConversationSource.project_id == project.id,
            )
        )
        if belongs_to_project is None:
            raise ValueError("Evidence message was not found in this project.")

    if origin != "user" and not (evidence_message_id or evidence_ref):
        raise ValueError("Non-user memory items require a message or artifact evidence reference.")
    if evidence_ref and len(evidence_ref) > 2048:
        raise ValueError("Evidence reference must be 2048 characters or less.")

    assertion = ProjectAssertion(
        project_id=project.id,
        kind=kind,
        content=cleaned,
        status="accepted" if origin == "user" else "proposed",
        origin=origin,
        evidence_message_id=evidence_message_id,
        evidence_ref=evidence_ref,
        user_confirmed=origin == "user",
        reviewed_at=datetime.now(timezone.utc) if origin == "user" else None,
    )
    session.add(assertion)
    session.flush()
    return assertion


def review_assertion(
    session: Session,
    project: Project,
    assertion_id: str,
    status: str,
) -> ProjectAssertion:
    if status not in REVIEW_STATES:
        raise ValueError("Review status must be 'accepted' or 'rejected'.")
    assertion = session.scalar(
        select(ProjectAssertion).where(
            ProjectAssertion.id == assertion_id,
            ProjectAssertion.project_id == project.id,
        )
    )
    if assertion is None:
        raise ValueError("Memory item was not found in this project.")
    assertion.status = status
    assertion.user_confirmed = True
    assertion.reviewed_at = datetime.now(timezone.utc)
    session.flush()
    return assertion


def update_assertion_state(
    session: Session,
    project: Project,
    assertion_id: str,
    *,
    implementation_state: str | None = None,
    validation_state: str | None = None,
    implementation_ref: str | None = None,
    validation_ref: str | None = None,
) -> ProjectAssertion:
    """Update implementation/validation evidence independently of review status."""
    if all(
        value is None
        for value in (implementation_state, validation_state, implementation_ref, validation_ref)
    ):
        raise ValueError("Specify at least one state or evidence reference to update.")
    if implementation_state is not None and implementation_state not in IMPLEMENTATION_STATES:
        raise ValueError(f"implementation state must be one of: {', '.join(sorted(IMPLEMENTATION_STATES))}.")
    if validation_state is not None and validation_state not in VALIDATION_STATES:
        raise ValueError(f"validation state must be one of: {', '.join(sorted(VALIDATION_STATES))}.")
    for label, value in (("Implementation", implementation_ref), ("Validation", validation_ref)):
        if value is not None and (not value.strip() or len(value) > 2048):
            raise ValueError(f"{label} evidence reference must be 1 to 2048 characters.")

    item = session.scalar(
        select(ProjectAssertion).where(
            ProjectAssertion.id == assertion_id,
            ProjectAssertion.project_id == project.id,
        )
    )
    if item is None:
        raise ValueError("Memory item was not found in this project.")

    next_implementation = implementation_state or item.implementation_state
    next_validation = validation_state or item.validation_state
    next_implementation_ref = implementation_ref.strip() if implementation_ref else item.implementation_ref
    next_validation_ref = validation_ref.strip() if validation_ref else item.validation_ref
    if next_implementation in {"artifact_found", "implemented"} and not next_implementation_ref:
        raise ValueError(f"Implementation state '{next_implementation}' requires --implementation-ref evidence.")
    if next_validation in {"passed", "failed"} and not next_validation_ref:
        raise ValueError(f"Validation state '{next_validation}' requires --validation-ref evidence.")

    item.implementation_state = next_implementation
    item.validation_state = next_validation
    item.implementation_ref = next_implementation_ref
    item.validation_ref = next_validation_ref
    session.flush()
    return item


def supersede_assertion(
    session: Session,
    project: Project,
    old_assertion_id: str,
    replacement_assertion_id: str,
) -> tuple[ProjectAssertion, ProjectAssertion]:
    """Mark one accepted memory item as replaced by another accepted item."""
    if old_assertion_id == replacement_assertion_id:
        raise ValueError("A memory item cannot supersede itself.")
    items = session.scalars(
        select(ProjectAssertion).where(
            ProjectAssertion.project_id == project.id,
            ProjectAssertion.id.in_((old_assertion_id, replacement_assertion_id)),
        )
    ).all()
    by_id = {item.id: item for item in items}
    old = by_id.get(old_assertion_id)
    replacement = by_id.get(replacement_assertion_id)
    if old is None or replacement is None:
        raise ValueError("Both memory items must exist in the selected project.")
    if session.get(AssertionSupersession, old.id) is not None:
        raise ValueError("The old memory item has already been superseded.")
    if old.status not in {"accepted", "proposed"} or replacement.status != "accepted":
        raise ValueError(
            "The replacement must be accepted first; the old item must be accepted or proposed."
        )

    session.add(
        AssertionSupersession(
            old_assertion_id=old.id,
            replacement_assertion_id=replacement.id,
        )
    )
    old.status = "superseded"
    old.reviewed_at = datetime.now(timezone.utc)
    session.flush()
    return old, replacement


def correct_assertion(
    session: Session,
    project: Project,
    assertion_id: str,
    corrected_content: str,
) -> tuple[ProjectAssertion, ProjectAssertion]:
    """Create a user-confirmed correction while retaining the prior assertion."""
    cleaned = corrected_content.strip()
    if not cleaned:
        raise ValueError("Corrected memory text cannot be empty.")
    if len(cleaned) > 4000:
        raise ValueError("Corrected memory text must be 4000 characters or less.")
    old = session.scalar(
        select(ProjectAssertion).where(
            ProjectAssertion.id == assertion_id,
            ProjectAssertion.project_id == project.id,
        )
    )
    if old is None:
        raise ValueError("Memory item was not found in this project.")
    if old.status not in {"accepted", "proposed"}:
        raise ValueError("Only accepted or proposed memory items can be corrected.")
    if old.content == cleaned:
        raise ValueError("Corrected text must differ from the existing memory item.")

    replacement = ProjectAssertion(
        project_id=old.project_id,
        kind=old.kind,
        content=cleaned,
        status="accepted",
        origin=old.origin,
        evidence_message_id=old.evidence_message_id,
        evidence_ref=old.evidence_ref,
        implementation_state="unknown",
        validation_state="not_run",
        user_confirmed=True,
        reviewed_at=datetime.now(timezone.utc),
    )
    session.add(replacement)
    session.flush()
    supersede_assertion(session, project, old.id, replacement.id)
    return old, replacement


def delete_assertion(session: Session, project: Project, assertion_id: str) -> ProjectAssertion:
    """Delete one project assertion and its outgoing supersession relation."""
    item = session.scalar(
        select(ProjectAssertion).where(
            ProjectAssertion.id == assertion_id,
            ProjectAssertion.project_id == project.id,
        )
    )
    if item is None:
        raise ValueError("Memory item was not found in this project.")
    incoming = session.scalar(
        select(AssertionSupersession.old_assertion_id).where(
            AssertionSupersession.replacement_assertion_id == item.id
        )
    )
    if incoming is not None:
        raise ValueError(
            "This item replaces an earlier memory item; delete that earlier item first "
            "or correct this item to preserve the history chain."
        )
    session.execute(
        delete(AssertionSupersession).where(
            AssertionSupersession.old_assertion_id == item.id
        )
    )
    session.delete(item)
    session.flush()
    return item


def find_conflict_candidates(
    session: Session, project: Project
) -> tuple[ConflictCandidate, ...]:
    """Find high-overlap, opposite-polarity accepted items for human review."""
    assertions = session.scalars(
        select(ProjectAssertion)
        .where(
            ProjectAssertion.project_id == project.id,
            ProjectAssertion.status == "accepted",
            ProjectAssertion.kind.in_(tuple(_MEMORY_KINDS_FOR_CONFLICTS)),
        )
        .order_by(ProjectAssertion.created_at)
    ).all()
    signatures = {item.id: _conflict_signature(item.content) for item in assertions}
    candidates = []
    for first, second in combinations(assertions, 2):
        if first.kind != second.kind:
            continue
        first_subject, first_polarity = signatures[first.id]
        second_subject, second_polarity = signatures[second.id]
        if first_polarity is None or second_polarity is None or first_polarity == second_polarity:
            continue
        shared = first_subject & second_subject
        union = first_subject | second_subject
        if not shared or len(shared) / max(1, len(union)) < 0.75:
            continue
        candidates.append(
            ConflictCandidate(first, second, tuple(sorted(shared)))
        )
    return tuple(candidates)


def extract_proposals(
    session: Session,
    project: Project,
    *,
    include_assistant: bool = False,
) -> tuple[ProjectAssertion, ...]:
    """Create evidence-linked proposals from messages not scanned by this ruleset.

    This deliberately does not infer accepted decisions or rewrite the source
    text. Every result stays proposed until a person reviews it. Scan records
    are versioned so a ruleset update can reprocess prior messages.
    """
    ruleset_version = (
        f"{EXTRACTION_RULESET_VERSION}:all-roles"
        if include_assistant
        else f"{EXTRACTION_RULESET_VERSION}:user-only"
    )
    already_scanned = select(ExtractionScan.message_id).where(
        ExtractionScan.message_id == ConversationMessage.id,
        ExtractionScan.ruleset_version == ruleset_version,
    )
    role_filter = (
        ConversationMessage.role.in_(("user", "assistant"))
        if include_assistant
        else ConversationMessage.role == "user"
    )
    messages = session.scalars(
        select(ConversationMessage)
        .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
        .join(ConversationSource, Conversation.source_id == ConversationSource.id)
        .where(
            ConversationSource.project_id == project.id,
            role_filter,
            ~already_scanned.exists(),
        )
        .order_by(ConversationMessage.sequence)
    ).all()

    created: list[ProjectAssertion] = []
    for message in messages:
        for sentence in _SENTENCE_SPLIT.split(message.content):
            statement = " ".join(sentence.split()).strip(" \t\r\n-*•")
            if len(statement) < 12 or len(statement) > 4000:
                continue
            if (
                _META_TRIGGER_MENTION.search(statement)
                and not _EXPLICIT_STATEMENT_LEAD.search(statement)
            ):
                continue
            kind = next(
                (candidate for candidate, pattern in _EXTRACTION_RULES if pattern.search(statement)),
                None,
            )
            if kind is None and statement.endswith("?"):
                kind = "question"
            if kind is None:
                continue

            existing = session.scalar(
                select(ProjectAssertion).where(
                    ProjectAssertion.project_id == project.id,
                    ProjectAssertion.kind == kind,
                    ProjectAssertion.content == statement,
                    ProjectAssertion.evidence_message_id == message.id,
                )
            )
            if existing is not None:
                continue
            created.append(
                create_assertion(
                    session,
                    project,
                    kind=kind,
                    content=statement,
                    origin="conversation",
                    evidence_message_id=message.id,
                )
            )
        session.add(
            ExtractionScan(
                message_id=message.id,
                ruleset_version=ruleset_version,
            )
        )
    session.flush()
    return tuple(created)
