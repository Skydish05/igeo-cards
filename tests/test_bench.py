from model_service.bench import predictions_record, summarize
from model_service.classifier import Prediction


def test_summarize_excludes_first_call_from_warm_stats():
    summary = summarize([500.0, 10.0, 20.0, 30.0])

    assert summary.first_ms == 500.0
    assert summary.n_warm == 3
    assert summary.median_ms == 20.0
    assert 20.0 < summary.p95_ms <= 30.0


def test_summarize_single_sample_has_no_warm_stats():
    summary = summarize([500.0])

    assert summary.n_warm == 0
    assert summary.median_ms is None
    assert summary.p95_ms is None


def test_predictions_record_keeps_rank_order_sorts_photos_and_keeps_tiny_scores():
    record = predictions_record(
        "test/siglip",
        300,
        {
            "mug.jpg": [Prediction("mug", 0.91234567), Prediction("cup", 0.4)],
            "cat.jpg": [Prediction("cat", 0.8), Prediction("dog", 0.0000123456789)],
        },
    )

    assert record == {
        "model": "test/siglip",
        "labels": 300,
        "photos": {
            "cat.jpg": [
                {"label_en": "cat", "score": 0.8},
                {"label_en": "dog", "score": 0.0000123457},
            ],
            "mug.jpg": [
                {"label_en": "mug", "score": 0.912346},
                {"label_en": "cup", "score": 0.4},
            ],
        },
    }
    assert list(record["photos"]) == ["cat.jpg", "mug.jpg"]
