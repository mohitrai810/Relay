"""Run conflict precision and recall on a labeled synthetic fixture."""

from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from relay.database import Base
from relay.memory import create_assertion, find_conflict_candidates
from relay.models import Project


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "conflict_eval_synthetic.json"


@dataclass(frozen=True)
class ConflictMetrics:
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float


def evaluate_fixture(path: Path = FIXTURE) -> ConflictMetrics:
    payload = json.loads(path.read_text(encoding="utf-8"))
    pairs = payload.get("pairs") if isinstance(payload, dict) else None
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("Conflict evaluation fixture must contain a non-empty pairs array.")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    true_positives = false_positives = false_negatives = 0
    try:
        with Session(engine) as session:
            for index, pair in enumerate(pairs):
                project = Project(name=f"Synthetic conflict case {index}")
                session.add(project)
                session.flush()
                create_assertion(
                    session, project, kind=pair["kind_a"], content=pair["a"], origin="user"
                )
                create_assertion(
                    session, project, kind=pair["kind_b"], content=pair["b"], origin="user"
                )
                found = bool(find_conflict_candidates(session, project))
                expected = bool(pair["conflict"])
                if found and expected:
                    true_positives += 1
                elif found:
                    false_positives += 1
                elif expected:
                    false_negatives += 1
            expected_count = sum(bool(pair["conflict"]) for pair in pairs)
            found_count = true_positives + false_positives
            return ConflictMetrics(
                true_positives,
                false_positives,
                false_negatives,
                true_positives / found_count if found_count else 0.0,
                true_positives / expected_count if expected_count else 0.0,
            )
    finally:
        engine.dispose()


def main() -> None:
    metrics = evaluate_fixture()
    print("Synthetic labeled fixture; these metrics are not real-project validation.")
    print(
        f"TP={metrics.true_positives} FP={metrics.false_positives} "
        f"FN={metrics.false_negatives} "
        f"precision={metrics.precision:.3f} recall={metrics.recall:.3f}"
    )


if __name__ == "__main__":
    main()
