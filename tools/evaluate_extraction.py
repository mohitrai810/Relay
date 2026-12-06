"""Run deterministic extraction metrics on a labeled local or synthetic fixture."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from relay.database import Base
from relay.memory import extract_proposals
from relay.models import Conversation, ConversationMessage, ConversationSource, Project


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "extraction_eval_synthetic.json"


@dataclass(frozen=True)
class ExtractionMetrics:
    true_positives: int
    false_positives: tuple[tuple[str, str], ...]
    false_negatives: tuple[tuple[str, str], ...]
    precision: float
    recall: float


def evaluate_fixture(path: Path = FIXTURE) -> ExtractionMetrics:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError("Evaluation fixture must contain a non-empty items array.")
    include_assistant = payload.get("include_assistant", False)
    if not isinstance(include_assistant, bool):
        raise ValueError("Fixture include_assistant must be true or false.")

    expected = {
        (entry["kind"], entry["content"])
        for item in items
        for entry in item.get("expected", [])
    }
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            project = Project(name="Synthetic extraction evaluation")
            session.add(project)
            session.flush()
            source = ConversationSource(
                project_id=project.id,
                platform="chatgpt",
                source_url="https://chatgpt.com/share/synthetic-evaluation",
            )
            session.add(source)
            session.flush()
            conversation = Conversation(source_id=source.id, content_hash="a" * 64)
            session.add(conversation)
            session.flush()
            for sequence, item in enumerate(items):
                session.add(
                    ConversationMessage(
                        conversation_id=conversation.id,
                        role=item["role"],
                        content=item["content"],
                        sequence=sequence,
                    )
                )
            session.flush()

            proposed = extract_proposals(
                session, project, include_assistant=include_assistant
            )
            predicted = {(item.kind, item.content) for item in proposed}
            true_positives = expected & predicted
            false_positives = tuple(sorted(predicted - expected))
            false_negatives = tuple(sorted(expected - predicted))
            precision = len(true_positives) / len(predicted) if predicted else 0.0
            recall = len(true_positives) / len(expected) if expected else 0.0
            return ExtractionMetrics(
                len(true_positives), false_positives, false_negatives, precision, recall
            )
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", nargs="?", type=Path, default=FIXTURE)
    args = parser.parse_args()
    metrics = evaluate_fixture(args.fixture)
    if args.fixture.resolve() == FIXTURE.resolve():
        print("Synthetic labeled fixture; these metrics are not real-project validation.")
    else:
        print(f"Labeled fixture: {args.fixture}; metrics apply only to this dataset.")
    print(
        f"TP={metrics.true_positives} FP={len(metrics.false_positives)} "
        f"FN={len(metrics.false_negatives)} "
        f"precision={metrics.precision:.3f} recall={metrics.recall:.3f}"
    )
    for kind, content in metrics.false_positives:
        print(f"False positive [{kind}]: {content}")
    for kind, content in metrics.false_negatives:
        print(f"Missed [{kind}]: {content}")


if __name__ == "__main__":
    main()
