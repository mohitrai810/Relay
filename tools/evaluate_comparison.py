"""Compare a conventional summary and Relay handoff against the same labels."""

from dataclasses import dataclass
import argparse
import json
import math
from pathlib import Path
import re


EVIDENCE_MARKER = re.compile(r"\[\[evidence:([^\]]+)\]\]", re.IGNORECASE)
LABELED_EVIDENCE = re.compile(
    r"^\s*(?:implementation|validation) evidence:\s*(.*?)\s*$", re.IGNORECASE
)
MARKDOWN_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>])")
TASK_OUTCOMES = {"completed", "partial", "blocked", "failed"}


def _emitted_evidence_references(text: str) -> tuple[str, ...]:
    """Read explicit markers and the evidence labels emitted by Relay handoffs."""
    references = EVIDENCE_MARKER.findall(text)
    for line in text.splitlines():
        match = LABELED_EVIDENCE.fullmatch(line)
        if match:
            reference = match.group(1).strip().rstrip(".")
            references.append(MARKDOWN_ESCAPE.sub(r"\1", reference))
    return tuple(dict.fromkeys(references))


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
    task_outcome: str | None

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


@dataclass(frozen=True)
class BatchMetrics:
    cases: int
    mean_decision_recall: float
    unsupported_claims_present: int
    unsupported_claims_total: int
    evidence_valid: int
    evidence_emitted: int
    mean_budget_fraction: float
    within_budget_cases: int
    rated_cases: int
    mean_continuation_rating: float | None
    task_outcomes: dict[str, int]

    @property
    def unsupported_claim_rate(self) -> float:
        return self.unsupported_claims_present / self.unsupported_claims_total if self.unsupported_claims_total else 0.0

    @property
    def evidence_validity(self) -> float | None:
        return self.evidence_valid / self.evidence_emitted if self.evidence_emitted else None


@dataclass(frozen=True)
class PairedBatchMetrics:
    cases: int
    mean_decision_recall_delta: float
    rated_pairs: int
    mean_rating_delta: float | None
    relay_rating_wins: int
    rating_ties: int
    relay_rating_losses: int
    outcome_pairs: int
    relay_completed_advantages: int
    baseline_completed_advantages: int
    both_completed: int
    neither_completed: int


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
    if not required:
        raise ValueError("required_items must contain at least one labeled item.")
    unsupported = _validate_phrases(payload.get("unsupported_claims", []), "unsupported_claims")
    references = payload.get("evidence_references", {})
    if not isinstance(references, dict) or not all(
        isinstance(ref, str) and isinstance(valid, bool) for ref, valid in references.items()
    ):
        raise ValueError("evidence_references must map reference strings to booleans.")
    budget = payload.get("budget_tokens")
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        raise ValueError("budget_tokens must be a positive integer.")

    required_found = sum(
        any(" ".join(phrase.casefold().split()) in normalized for phrase in item["phrases"])
        for item in required
    )
    unsupported_found = sum(
        any(" ".join(phrase.casefold().split()) in normalized for phrase in item["phrases"])
        for item in unsupported
    )
    emitted_refs = _emitted_evidence_references(text)
    evidence_valid = sum(references.get(ref, False) for ref in emitted_refs)
    rating = output.get("continuation_rating")
    if rating is not None and (
        not isinstance(rating, int) or isinstance(rating, bool) or rating < 1 or rating > 5
    ):
        raise ValueError("continuation_rating must be an integer from 1 to 5 or null.")
    task_outcome = output.get("task_outcome")
    if task_outcome is not None and (
        not isinstance(task_outcome, str) or task_outcome not in TASK_OUTCOMES
    ):
        raise ValueError(
            "task_outcome must be completed, partial, blocked, failed, or null."
        )
    outcome_notes = output.get("task_outcome_notes", "")
    if not isinstance(outcome_notes, str):
        raise ValueError("task_outcome_notes must be text.")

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
        task_outcome=task_outcome,
    )


def evaluate_comparison(path: Path) -> dict[str, OutputMetrics]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read comparison fixture: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Comparison fixture must be a JSON object.")
    if not isinstance(payload.get("task"), str) or not payload["task"].strip():
        raise ValueError("Comparison fixture needs a non-empty task.")
    outputs = payload.get("outputs")
    if not isinstance(outputs, dict) or not {"baseline", "relay"} <= outputs.keys():
        raise ValueError("outputs must contain both baseline and relay entries.")
    return {
        name: _evaluate_output(payload, outputs[name])
        for name in ("baseline", "relay")
    }


def evaluate_batch(directory: Path) -> dict[str, BatchMetrics | PairedBatchMetrics]:
    paths = sorted(path for path in directory.glob("*.json") if not path.stem.endswith("_template"))
    if not paths:
        raise ValueError(f"No comparison JSON fixtures found in {directory}.")
    totals: dict[str, list[OutputMetrics]] = {"baseline": [], "relay": []}
    paired: list[tuple[OutputMetrics, OutputMetrics]] = []
    for path in paths:
        case_metrics = evaluate_comparison(path)
        paired.append((case_metrics["baseline"], case_metrics["relay"]))
        for name, metrics in case_metrics.items():
            totals[name].append(metrics)

    summaries = {}
    for name, cases in totals.items():
        rated = [item.continuation_rating for item in cases if item.continuation_rating is not None]
        summaries[name] = BatchMetrics(
            cases=len(cases),
            mean_decision_recall=sum(item.decision_recall for item in cases) / len(cases),
            unsupported_claims_present=sum(item.unsupported_claims_present for item in cases),
            unsupported_claims_total=sum(item.unsupported_claims_total for item in cases),
            evidence_valid=sum(item.evidence_valid for item in cases),
            evidence_emitted=sum(item.evidence_emitted for item in cases),
            mean_budget_fraction=sum(
                item.estimated_tokens / item.budget_tokens for item in cases
            ) / len(cases),
            within_budget_cases=sum(item.within_budget for item in cases),
            rated_cases=len(rated),
            mean_continuation_rating=sum(rated) / len(rated) if rated else None,
            task_outcomes={
                outcome: sum(item.task_outcome == outcome for item in cases)
                for outcome in sorted(TASK_OUTCOMES)
            },
        )
    rated_pairs = [
        (baseline.continuation_rating, relay.continuation_rating)
        for baseline, relay in paired
        if baseline.continuation_rating is not None
        and relay.continuation_rating is not None
    ]
    rating_deltas = [relay - baseline for baseline, relay in rated_pairs]
    outcome_pairs = [
        (baseline.task_outcome, relay.task_outcome)
        for baseline, relay in paired
        if baseline.task_outcome is not None and relay.task_outcome is not None
    ]
    summaries["paired"] = PairedBatchMetrics(
        cases=len(paired),
        mean_decision_recall_delta=sum(
            relay.decision_recall - baseline.decision_recall
            for baseline, relay in paired
        ) / len(paired),
        rated_pairs=len(rated_pairs),
        mean_rating_delta=(sum(rating_deltas) / len(rating_deltas)) if rating_deltas else None,
        relay_rating_wins=sum(delta > 0 for delta in rating_deltas),
        rating_ties=sum(delta == 0 for delta in rating_deltas),
        relay_rating_losses=sum(delta < 0 for delta in rating_deltas),
        outcome_pairs=len(outcome_pairs),
        relay_completed_advantages=sum(
            relay == "completed" and baseline != "completed"
            for baseline, relay in outcome_pairs
        ),
        baseline_completed_advantages=sum(
            baseline == "completed" and relay != "completed"
            for baseline, relay in outcome_pairs
        ),
        both_completed=sum(
            baseline == relay == "completed" for baseline, relay in outcome_pairs
        ),
        neither_completed=sum(
            baseline != "completed" and relay != "completed"
            for baseline, relay in outcome_pairs
        ),
    )
    return summaries


def _format_rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare conventional summaries and Relay handoffs against labels."
    )
    parser.add_argument(
        "path",
        type=Path,
        help="A labeled fixture JSON file or a directory of comparison cases.",
    )
    args = parser.parse_args()
    try:
        path = args.path
        if path.is_dir():
            summaries = evaluate_batch(path)
            print("Batch comparison; token counts remain approximate char/4 estimates.")
            for name in ("baseline", "relay"):
                result = summaries[name]
                print(
                    f"{name}: cases={result.cases}, mean_decision_recall="
                    f"{result.mean_decision_recall:.1%}, unsupported_claims="
                    f"{result.unsupported_claims_present}/{result.unsupported_claims_total} "
                    f"({result.unsupported_claim_rate:.1%}), evidence_validity="
                    f"{result.evidence_valid}/{result.evidence_emitted} "
                    f"({_format_rate(result.evidence_validity)}), mean_budget_fraction="
                    f"{result.mean_budget_fraction:.1%}, within_budget="
                    f"{result.within_budget_cases}/{result.cases}, continuation_rating="
                    f"{result.mean_continuation_rating if result.mean_continuation_rating is not None else 'not rated'} "
                    f"({result.rated_cases} cases)"
                )
                print(
                    f"  task outcomes: completed={result.task_outcomes['completed']}, "
                    f"partial={result.task_outcomes['partial']}, "
                    f"blocked={result.task_outcomes['blocked']}, failed={result.task_outcomes['failed']}"
                )
            paired = summaries["paired"]
            mean_rating = (
                f"{paired.mean_rating_delta:+.2f}"
                if paired.mean_rating_delta is not None
                else "n/a"
            )
            print(
                f"paired: cases={paired.cases}, mean_decision_recall_delta="
                f"{paired.mean_decision_recall_delta:+.1%}, rated_pairs={paired.rated_pairs}, "
                f"mean_rating_delta={mean_rating}"
            )
            print(
                f"paired rating outcomes: Relay wins={paired.relay_rating_wins}, "
                f"ties={paired.rating_ties}, losses={paired.relay_rating_losses}"
            )
            print(
                f"paired task outcomes: complete pairs={paired.outcome_pairs}, "
                f"Relay completed advantage={paired.relay_completed_advantages}, "
                f"baseline completed advantage={paired.baseline_completed_advantages}, "
                f"both completed={paired.both_completed}, neither completed={paired.neither_completed}"
            )
            return
        metrics = evaluate_comparison(path)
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
