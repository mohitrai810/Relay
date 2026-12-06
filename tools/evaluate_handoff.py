"""Evaluate synthetic handoff coverage at the brief's 4,000-token target."""

from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from relay.compiler import compile_handoff
from relay.database import Base
from relay.memory import create_assertion, supersede_assertion
from relay.models import Project


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "handoff_eval_synthetic.json"


@dataclass(frozen=True)
class HandoffMetrics:
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    estimated_tokens: int
    within_budget: bool


def evaluate_fixture(path: Path = FIXTURE) -> HandoffMetrics:
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("Handoff fixture must contain a non-empty items array.")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            project = Project(name="Synthetic handoff evaluation")
            session.add(project)
            session.flush()
            assertions = []
            replacements = []
            for index, entry in enumerate(entries):
                status = entry["status"]
                item = create_assertion(
                    session,
                    project,
                    kind=entry["kind"],
                    content=entry["content"],
                    origin="user" if status in {"accepted", "superseded"} else "repository",
                    evidence_ref="synthetic-evaluation" if status == "proposed" else None,
                )
                assertions.append(item)
                if status == "superseded":
                    replacement = next(
                        (value for value in entries if value["content"] == entry.get("replacement")),
                        None,
                    )
                    if replacement is None:
                        raise ValueError("Superseded fixture item must name its replacement.")
                    replacements.append((index, entries.index(replacement)))
            for old_index, new_index in replacements:
                supersede_assertion(session, project, assertions[old_index].id, assertions[new_index].id)

            result = compile_handoff(
                session, project, payload["task"], budget=payload.get("budget", 4000)
            )
            selected = set(result.included_assertion_ids)
            true_positives = sum(
                1 for item, entry in zip(assertions, entries)
                if entry["include"] and item.id in selected
            )
            false_positives = sum(
                1 for item, entry in zip(assertions, entries)
                if not entry["include"] and item.id in selected
            )
            false_negatives = sum(
                1 for item, entry in zip(assertions, entries)
                if entry["include"] and item.id not in selected
            )
            expected_count = sum(bool(entry["include"]) for entry in entries)
            selected_count = true_positives + false_positives
            return HandoffMetrics(
                true_positives,
                false_positives,
                false_negatives,
                true_positives / selected_count if selected_count else 0.0,
                true_positives / expected_count if expected_count else 0.0,
                result.estimated_tokens,
                result.estimated_tokens <= payload.get("budget", 4000),
            )
    finally:
        engine.dispose()


def main() -> None:
    metrics = evaluate_fixture()
    print("Synthetic labeled fixture; these metrics are not real-project validation.")
    print(
        f"TP={metrics.true_positives} FP={metrics.false_positives} "
        f"FN={metrics.false_negatives} precision={metrics.precision:.3f} "
        f"recall={metrics.recall:.3f} estimated_tokens={metrics.estimated_tokens} "
        f"within_budget={metrics.within_budget}"
    )


if __name__ == "__main__":
    main()
