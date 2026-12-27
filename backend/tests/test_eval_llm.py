"""Offline unit tests for scripts/eval_llm.py (Day 4, Stage 4).

Never connects to Ollama or PostgreSQL, and never inspects data/eval/.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.ai.classifier import ClassificationOutcome, ClassificationResult
from scripts import eval_llm


def _make_outcome(
    label: str,
    *,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
) -> ClassificationOutcome:
    return ClassificationOutcome(
        result=ClassificationResult(
            complaint_type=label,
            sentiment="neutral",
            urgency="medium",
        ),
        classification_source="fallback" if fallback_used else "ollama",
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
    )


def _write_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    header = "dev_id,message,expected_type,category,notes\n"
    body = "".join(
        f'{r["dev_id"]},"{r["message"]}",{r["expected_type"]},{r["category"]},"{r["notes"]}"\n'
        for r in rows
    )
    path.write_text(header + body, encoding="utf-8")
    return path


def _sample_rows(count: int = 30) -> list[dict[str, str]]:
    labels = eval_llm.LABELS
    cats = ("clean", "hinglish", "typo", "ambiguous")
    return [
        {
            "dev_id": str(i + 1),
            "message": f"Sample message number {i + 1}",
            "expected_type": labels[i % len(labels)],
            "category": cats[i % len(cats)],
            "notes": f"Note {i + 1}",
        }
        for i in range(count)
    ]


# --- Dataset validation & path safety ---


def test_real_dev_dataset_has_30_balanced_rows() -> None:
    examples = eval_llm.load_dev_dataset(eval_llm.DEFAULT_DEV_CSV)
    assert len(examples) == 30
    assert len({e.dev_id for e in examples}) == 30
    for label in eval_llm.LABELS:
        assert sum(1 for e in examples if e.expected_type == label) == 5
    assert {e.category for e in examples} == {"clean", "hinglish", "typo", "ambiguous"}


@pytest.mark.parametrize(
    "bad_path",
    [
        ROOT / "data" / "eval" / "test_complaints.csv",
        ROOT / "data" / "dev" / ".." / "eval" / "anything.csv",
        ROOT / "data" / "eval",
    ],
)
def test_eval_dir_paths_are_rejected_without_reading(bad_path: Path) -> None:
    with pytest.raises(ValueError, match="data/eval/"):
        eval_llm.load_dev_dataset(bad_path)


def test_dataset_validation_rejects_bad_count_duplicate_id_bad_label_and_long_msg(
    tmp_path: Path,
) -> None:
    # Wrong count
    p_short = _write_csv(tmp_path / "short.csv", _sample_rows(5))
    with pytest.raises(ValueError, match="Expected exactly 30 rows"):
        eval_llm.load_dev_dataset(p_short)

    # Duplicate ID
    rows_dup = _sample_rows(30)
    rows_dup[1]["dev_id"] = "1"
    with pytest.raises(ValueError, match="Duplicate dev_id"):
        eval_llm.load_dev_dataset(_write_csv(tmp_path / "dup.csv", rows_dup))

    # Invalid label
    rows_lbl = _sample_rows(30)
    rows_lbl[0]["expected_type"] = "billing_error"
    with pytest.raises(ValueError, match="invalid expected_type"):
        eval_llm.load_dev_dataset(_write_csv(tmp_path / "lbl.csv", rows_lbl))

    # Empty message
    rows_empty = _sample_rows(30)
    rows_empty[0]["message"] = "   "
    with pytest.raises(ValueError, match="empty message"):
        eval_llm.load_dev_dataset(_write_csv(tmp_path / "empty.csv", rows_empty))

    # Oversized message
    rows_long = _sample_rows(30)
    rows_long[0]["message"] = "x" * 2001
    with pytest.raises(ValueError, match="MAX_MESSAGE_LENGTH"):
        eval_llm.load_dev_dataset(_write_csv(tmp_path / "long.csv", rows_long))


# --- Metrics, confusion matrix, zero-division, fallback, and latency stats ---


def test_metrics_exact_calculation_and_confusion_matrix_order() -> None:
    preds = [
        eval_llm.ExamplePrediction(1, "clean", "delayed", "delayed", True, "ollama", False, None, 0.5, "m1"),
        eval_llm.ExamplePrediction(2, "clean", "delayed", "damaged", False, "ollama", False, None, 0.6, "m2"),
        eval_llm.ExamplePrediction(3, "hinglish", "damaged", "damaged", True, "ollama", False, None, 0.7, "m3"),
        eval_llm.ExamplePrediction(4, "typo", "missing_item", "unclear", False, "fallback", True, "timeout", 15.0, "m4"),
        eval_llm.ExamplePrediction(5, "ambiguous", "unclear", "unclear", True, "ollama", False, None, 0.4, "m5"),
    ]
    m = eval_llm.compute_metrics(preds)

    assert m["total"] == 5
    assert m["correct"] == 3
    assert m["accuracy"] == pytest.approx(0.6)

    # delayed: tp=1, sup=2, pred=1 -> P=1, R=0.5, F1=2/3
    assert m["per_class"]["delayed"]["precision"] == pytest.approx(1.0)
    assert m["per_class"]["delayed"]["recall"] == pytest.approx(0.5)
    assert m["per_class"]["delayed"]["f1"] == pytest.approx(2 / 3)
    # damaged: tp=1, sup=1, pred=2 -> P=0.5, R=1.0, F1=2/3
    assert m["per_class"]["damaged"]["f1"] == pytest.approx(2 / 3)
    # unclear: tp=1, sup=1, pred=2 -> P=0.5, R=1.0, F1=2/3
    assert m["per_class"]["unclear"]["f1"] == pytest.approx(2 / 3)
    # missing_item, wrong_item, refund_delay -> 0.0 (safe zero division)
    for zero_lbl in ("missing_item", "wrong_item", "refund_delay"):
        assert m["per_class"][zero_lbl]["f1"] == 0.0

    expected_macro = (2 / 3 + 2 / 3 + 0.0 + 0.0 + 0.0 + 2 / 3) / 6
    assert m["macro_f1"] == pytest.approx(expected_macro)

    assert m["confusion_matrix"]["delayed"]["damaged"] == 1
    assert m["confusion_matrix"]["missing_item"]["unclear"] == 1
    assert m["fallback_count"] == 1
    assert m["fallback_reasons"] == {"timeout": 1}
    assert m["category_accuracy"]["clean"] == {"total": 2, "correct": 1, "accuracy": 0.5}
    assert m["latency"]["exceeding_10s"] == 1
    assert len(m["misclassifications"]) == 2


def test_nearest_rank_p95_and_latency_stats() -> None:
    vals = [float(i) for i in range(1, 21)]  # 1..20 -> ceil(0.95 * 20) = 19 -> 19.0
    stats = eval_llm.compute_latency_stats(vals)
    assert stats["min_seconds"] == 1.0
    assert stats["max_seconds"] == 20.0
    assert stats["mean_seconds"] == pytest.approx(10.5)
    assert stats["median_seconds"] == pytest.approx(10.5)
    assert stats["p95_seconds"] == 19.0
    assert stats["total_seconds"] == pytest.approx(210.0)
    assert stats["exceeding_10s"] == 10


# --- Leakage boundary, warmup separation, exit codes, and JSON output ---


def test_run_evaluation_passes_only_message_and_separates_warmup() -> None:
    examples = [
        eval_llm.DevExample(10, "msg-alpha", "delayed", "clean", "SECRET_NOTE"),
        eval_llm.DevExample(11, "msg-beta", "damaged", "hinglish", "OTHER_NOTE"),
    ]
    seen_args: list[tuple] = []

    def fake_classifier(message: str, *, client=None) -> ClassificationOutcome:
        seen_args.append((message, client is not None))
        if message == "msg-alpha":
            return _make_outcome("delayed")
        return _make_outcome("damaged")

    report = eval_llm.run_evaluation(
        examples,
        classifier_fn=fake_classifier,
        warmup_message="warmup-only",
    )

    assert [m for m, _has_client in seen_args] == ["warmup-only", "msg-alpha", "msg-beta"]
    assert all(has_client for _m, has_client in seen_args)
    assert report["warmup"] is not None
    assert report["metrics"]["latency"]["count"] == 2
    assert report["metrics"]["macro_f1"] == pytest.approx(
        2 / 6  # Only 2 of 6 classes present in this tiny synthetic run
    )


def test_main_exit_codes_and_json_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_path = _write_csv(tmp_path / "dev.csv", _sample_rows(30))
    json_out = tmp_path / "out" / "report.json"

    def always_unclear(message: str, *, client=None) -> ClassificationOutcome:
        return _make_outcome("unclear")

    monkeypatch.setattr(eval_llm, "classify_complaint", always_unclear)

    # Default exit code is 0 even when macro-F1 is below 0.85
    rc_default = eval_llm.main(["--dataset", str(csv_path), "--json-out", str(json_out)])
    assert rc_default == 0
    assert json_out.exists()
    saved = json.loads(json_out.read_text(encoding="utf-8"))
    assert saved["metrics"]["total"] == 30
    assert saved["metrics"]["macro_f1"] < 0.85

    # Explicit --min-macro-f1 returns exit code 1 when below threshold
    rc_strict = eval_llm.main(["--dataset", str(csv_path), "--min-macro-f1", "0.85"])
    assert rc_strict == 1
