from tools.evaluate_extraction import evaluate_fixture


def test_synthetic_extraction_evaluation_baseline():
    metrics = evaluate_fixture()

    assert metrics.true_positives == 8
    assert metrics.false_positives == ()
    assert metrics.false_negatives == ()
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
