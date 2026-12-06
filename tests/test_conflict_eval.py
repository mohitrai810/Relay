from tools.evaluate_conflicts import evaluate_fixture


def test_synthetic_conflict_evaluation_baseline():
    metrics = evaluate_fixture()

    assert metrics.true_positives == 3
    assert metrics.false_positives == 0
    assert metrics.false_negatives == 0
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
