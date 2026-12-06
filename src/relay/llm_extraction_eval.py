"""Evaluate configured LLM extraction on a manually labeled local fixture."""

from dataclasses import dataclass
import json
from pathlib import Path

from relay.llm_extraction import (
    LLMExtractionError,
    _Message,
    _batches,
    _complete_chat,
    _validated_items,
)


@dataclass(frozen=True)
class LLMExtractionMetrics:
    true_positives: int
    false_positives: tuple[tuple[str, str], ...]
    false_negatives: tuple[tuple[str, str], ...]
    precision: float
    recall: float
    rejected_items: int


def evaluate_llm_fixture(
    path: Path,
    *,
    provider: str,
    model: str,
    token: str,
    completion=None,
) -> LLMExtractionMetrics:
    """Score extraction on labeled fixture data; sending requires caller consent."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LLMExtractionError("Evaluation fixture could not be read as UTF-8 JSON.") from exc
    entries = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise LLMExtractionError("Evaluation fixture must contain a non-empty items array.")
    include_assistant = payload.get("include_assistant", False)
    if not isinstance(include_assistant, bool):
        raise LLMExtractionError("Fixture include_assistant must be true or false.")

    messages = []
    expected: set[tuple[str, str]] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise LLMExtractionError("Evaluation fixture items must be JSON objects.")
        role, content = entry.get("role"), entry.get("content")
        labels = entry.get("expected", [])
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise LLMExtractionError("Each fixture item needs a user/assistant role and text content.")
        if not isinstance(labels, list):
            raise LLMExtractionError("Each fixture expected value must be an array.")
        if role == "user" or include_assistant:
            message_id = entry.get("message_id") or f"fixture-{index}"
            messages.append(_Message(str(message_id), role, content))
            for label in labels:
                if (
                    not isinstance(label, dict)
                    or set(label) != {"kind", "content"}
                    or not isinstance(label["kind"], str)
                    or not isinstance(label["content"], str)
                ):
                    raise LLMExtractionError("Expected labels require string kind and content fields.")
                expected.add((label["kind"], label["content"]))

    predicted: set[tuple[str, str]] = set()
    rejected_items = 0
    complete = completion or _complete_chat
    for batch in _batches(messages):
        user_payload = json.dumps(
            [{"message_id": item.id, "role": item.role, "text": item.content} for item in batch],
            ensure_ascii=False,
        )
        raw = complete(provider, model, token, user_payload)
        valid_items, rejected = _validated_items(raw, batch)
        rejected_items += rejected
        predicted.update((item["kind"], item["content"]) for item in valid_items)

    true_positives = expected & predicted
    false_positives = tuple(sorted(predicted - expected))
    false_negatives = tuple(sorted(expected - predicted))
    precision = len(true_positives) / len(predicted) if predicted else 0.0
    recall = len(true_positives) / len(expected) if expected else 0.0
    return LLMExtractionMetrics(
        len(true_positives), false_positives, false_negatives, precision, recall,
        rejected_items,
    )
