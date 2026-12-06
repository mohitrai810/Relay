"""Compare a conventional summary and Relay handoff against the same labels."""

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sys


EVIDENCE_MARKER = re.compile(r"\[\[evidence:([^\]]+)\]\]", re.IGNORECASE)


@dataclass(frozen=True)
class OutputMetrics:
    required_found: int
    required_total: int
    unsupported_claims_present: int
    unsupported_claims_total: int
    evidence_valid: int
    evidence_emitted: int
    estimated_tokens: int
    budget_tokens: int
    continuation_rating: int | None

    @property
    def decision_recall(self) -> float:
        return self.required_found / self.required_total if self.required_total else 1.0

    @property
    def unsupported_claim_rate(self) -> float:
        return (
            self.unsupported_claims_present / self.unsupported_claims_total
            if self.unsupported_claims_total
            else 0.0
        )

    @property
    def evidence_validity(self) -> float | None:
        return self.evidence_valid / self.evidence_emitted if self.evidence_emitted else None

    @property
    def within_budget(self) -> bool:
        return self.estimated_tokens <= self.budget_tokens


def _validate_phrases(items: object, label: str) -> list[dict]:
    if not isinstance(items, list):
        raise ValueError(f"{label} must be an array.")
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("id"):
            raise ValueError(f"{label}[{index}] needs an id.")
        phrases = item.get("phrases")
        if not isinstance(phrases, list) or not phrases or not all(
            isinstance(value, str) and value.strip() for value in phrases
        ):
            raise ValueError(f"{label}[{index}].phrases must contain non-empty strings.")
    return items


def _evaluate_output(payload: dict, output: object) -> OutputMetrics:
    if not isinstance(output, dict) or not isinstance(output.get("text"), str):
        raise ValueError("Each output needs a text field.")
    text = output["text"]
    normalized = " ".join(text.casefold().split())
    required = _validate_phrases(payload.get("required_items"), "required_items")
    unsupported = _validate_phrases(payload.get("unsupported_claims", []), "unsupported_claims")
    references = payload.get("evidence_references", {})
    if not isinstance(references, dict) or not all(
        isinstance(ref, str) and isinstance(valid, bool) for ref, valid in references.items()
    ):
        raise ValueError("evidence_references must map reference strings to booleans.")
    budget = payload.get("budget_tokens")
    if not isinstance(budget, int) or budget <= 0:
        raise ValueError("budget_tokens must be a positive integer.")

    required_found = sum(
        any(" ".join(phrase.casefold().split()) in normalized for phrase in item["phrases"])
        for item in required
    )
    unsupported_found = sum(
        any(" ".join(phrase.casefold().split()) in normalized for phrase in item["phrases"])
        for item in unsupported
    )
    emitted_refs = EVIDENCE_MARKER.findall(text)
    evidence_valid = sum(references.get(ref, False) for ref in emitted_refs)
    rating = output.get("continuation_rating")
    if rating is not None and (not isinstance(rating, int) or rating < 1 or rating > 5):
        raise ValueError("continuation_rating must be an integer from 1 to 5 or null.")

    # Deliberately approximate until the study selects a target tokenizer.
    estimated_tokens = math.ceil(len(text) / 4)
    return OutputMetrics(
        required_found=required_found,
        required_total=len(required),
        unsupported_claims_present=unsupported_found,
        unsupported_claims_total=len(unsupported),
        evidence_valid=evidence_valid,
        evidence_emitted=len(emitted_refs),
        estimated_tokens=estimated_tokens,
        budget_tokens=budget,
        continuation_rating=rating,
    )


def evaluate_comparison(path: Path) -> dict[str, OutputMetrics]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read comparison fixture: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Comparison fixture must be a JSON object.")
    outputs = payload.get("outputs")
    if not isinstance(outputs, dict) or not {"baseline", "relay"} <= outputs.keys():
        raise ValueError("outputs must contain both baseline and relay entries.")
    return {
        name: _evaluate_output(payload, outputs[name])
        for name in ("baseline", "relay")
    }


def _format_rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m tools.evaluate_comparison <labeled-fixture.json>")
    try:
        metrics = evaluate_comparison(Path(sys.argv[1]))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print("Comparison scores use exact labeled phrases and approximate char/4 token counts.")
    print("Synthetic fixture results are not real-project or user-study evidence.")
    for name, result in metrics.items():
        print(
            f"{name}: decision_recall={result.required_found}/{result.required_total} "
            f"({result.decision_recall:.1%}), unsupported_claims="
            f"{result.unsupported_claims_present}/{result.unsupported_claims_total} "
            f"({result.unsupported_claim_rate:.1%}), evidence_validity="
            f"{result.evidence_valid}/{result.evidence_emitted} "
            f"({_format_rate(result.evidence_validity)}), estimated_tokens="
            f"{result.estimated_tokens}/{result.budget_tokens}, "
            f"within_budget={result.within_budget}, "
            f"continuation_rating={result.continuation_rating or 'not rated'}"
        )


if __name__ == "__main__":
    main()
