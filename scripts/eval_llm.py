"""Offline-metrics development evaluator for the Ollama complaint classifier (Day 4, Stage 4).

Strictly isolated from PostgreSQL, deterministic policy evaluation, and `data/eval/`.
Only `row["message"]` is passed to `classify_complaint()`. All metrics are computed
using Python stdlib only (no external ML packages required).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.ai.classifier import (
    MAX_MESSAGE_LENGTH,
    ClassificationOutcome,
    classify_complaint,
)
from backend.app.config import settings

LABELS: tuple[str, ...] = (
    "delayed",
    "damaged",
    "missing_item",
    "wrong_item",
    "refund_delay",
    "unclear",
)
ALLOWED_CATEGORIES: frozenset[str] = frozenset({"clean", "hinglish", "typo", "ambiguous"})
DEFAULT_DEV_CSV = ROOT / "data" / "dev" / "dev_complaints.csv"
EVAL_DIR = (ROOT / "data" / "eval").resolve()
EXPECTED_DEV_ROW_COUNT = 30
LATENCY_TARGET_SECONDS = 10.0

REQUIRED_COLUMNS: tuple[str, ...] = (
    "dev_id",
    "message",
    "expected_type",
    "category",
    "notes",
)


@dataclass(frozen=True)
class DevExample:
    dev_id: int
    message: str
    expected_type: str
    category: str
    notes: str


@dataclass(frozen=True)
class ExamplePrediction:
    dev_id: int
    category: str
    expected_type: str
    predicted_type: str
    correct: bool
    classification_source: str
    fallback_used: bool
    fallback_reason: str | None
    latency_seconds: float
    message_preview: str


def _is_inside_eval_dir(path: Path) -> bool:
    """Reject any path resolving to or inside `data/eval/` without listing/reading it."""
    resolved = path.resolve()
    try:
        resolved.relative_to(EVAL_DIR)
        return True
    except ValueError:
        return False


def validate_dataset_path(path: Path) -> Path:
    if _is_inside_eval_dir(path):
        raise ValueError(
            "Refusing to run dev LLM evaluator against data/eval/. "
            "Use data/dev/dev_complaints.csv during Stage 4."
        )
    return path


def load_dev_dataset(
    path: Path = DEFAULT_DEV_CSV,
    *,
    expected_count: int | None = EXPECTED_DEV_ROW_COUNT,
) -> list[DevExample]:
    """Load and validate a development CSV without touching `data/eval/`."""
    safe_path = validate_dataset_path(path)
    if not safe_path.exists():
        raise FileNotFoundError(f"Development dataset not found: {safe_path}")

    with safe_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError("CSV file is missing a header row.")
        missing_cols = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
        if missing_cols:
            raise ValueError(f"CSV file is missing required columns: {missing_cols}")
        raw_rows = list(reader)

    if expected_count is not None and len(raw_rows) != expected_count:
        raise ValueError(
            f"Expected exactly {expected_count} rows in {safe_path.name}, found {len(raw_rows)}."
        )

    examples: list[DevExample] = []
    seen_ids: set[int] = set()
    for idx, row in enumerate(raw_rows, start=1):
        raw_id = (row.get("dev_id") or "").strip()
        try:
            dev_id = int(raw_id)
        except ValueError as exc:
            raise ValueError(f"Row {idx} has non-integer dev_id: {raw_id!r}") from exc
        if dev_id in seen_ids:
            raise ValueError(f"Duplicate dev_id detected: {dev_id}")
        seen_ids.add(dev_id)

        message = row.get("message") or ""
        if not message.strip():
            raise ValueError(f"dev_id={dev_id} has an empty message.")
        if len(message) > MAX_MESSAGE_LENGTH:
            raise ValueError(
                f"dev_id={dev_id} message exceeds MAX_MESSAGE_LENGTH ({MAX_MESSAGE_LENGTH})."
            )

        expected_type = (row.get("expected_type") or "").strip()
        if expected_type not in LABELS:
            raise ValueError(
                f"dev_id={dev_id} has invalid expected_type: {expected_type!r} "
                f"(allowed: {list(LABELS)})"
            )

        category = (row.get("category") or "").strip()
        if category not in ALLOWED_CATEGORIES:
            raise ValueError(
                f"dev_id={dev_id} has invalid category: {category!r} "
                f"(allowed: {sorted(ALLOWED_CATEGORIES)})"
            )

        notes = (row.get("notes") or "").strip()
        examples.append(
            DevExample(
                dev_id=dev_id,
                message=message,
                expected_type=expected_type,
                category=category,
                notes=notes,
            )
        )

    return examples


def nearest_rank_percentile(values: list[float], percentile: float) -> float:
    """Compute nearest-rank percentile for a non-empty list of floats."""
    if not values:
        return 0.0
    if not (0.0 < percentile <= 100.0):
        raise ValueError(f"percentile must be in (0, 100], got {percentile}")
    ordered = sorted(values)
    rank = math.ceil((percentile / 100.0) * len(ordered))
    idx = max(0, min(len(ordered) - 1, rank - 1))
    return ordered[idx]


def compute_latency_stats(latencies: list[float]) -> dict[str, Any]:
    if not latencies:
        return {
            "count": 0,
            "min_seconds": 0.0,
            "mean_seconds": 0.0,
            "median_seconds": 0.0,
            "p95_seconds": 0.0,
            "max_seconds": 0.0,
            "total_seconds": 0.0,
            "exceeding_10s": 0,
        }
    return {
        "count": len(latencies),
        "min_seconds": min(latencies),
        "mean_seconds": statistics.fmean(latencies),
        "median_seconds": statistics.median(latencies),
        "p95_seconds": nearest_rank_percentile(latencies, 95.0),
        "max_seconds": max(latencies),
        "total_seconds": sum(latencies),
        "exceeding_10s": sum(1 for t in latencies if t > LATENCY_TARGET_SECONDS),
    }


def compute_metrics(
    predictions: list[ExamplePrediction],
    *,
    labels: tuple[str, ...] = LABELS,
) -> dict[str, Any]:
    """Compute accuracy, per-class P/R/F1, macro-F1, confusion matrix, slices, and fallbacks."""
    total = len(predictions)
    correct = sum(1 for p in predictions if p.correct)
    accuracy = (correct / total) if total > 0 else 0.0

    matrix: dict[str, dict[str, int]] = {
        exp: {pred: 0 for pred in labels} for exp in labels
    }
    for p in predictions:
        matrix[p.expected_type][p.predicted_type] += 1

    per_class: dict[str, dict[str, Any]] = {}
    f1_scores: list[float] = []
    for label in labels:
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        predicted_total = sum(matrix[exp][label] for exp in labels)
        precision = (tp / predicted_total) if predicted_total > 0 else 0.0
        recall = (tp / support) if support > 0 else 0.0
        f1 = (
            (2.0 * precision * recall / (precision + recall))
            if (precision + recall) > 0.0
            else 0.0
        )
        per_class[label] = {
            "support": support,
            "predicted": predicted_total,
            "tp": tp,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
        f1_scores.append(f1)

    macro_f1 = (sum(f1_scores) / len(labels)) if labels else 0.0

    category_stats: dict[str, dict[str, Any]] = {}
    for cat in sorted({p.category for p in predictions}):
        cat_preds = [p for p in predictions if p.category == cat]
        cat_correct = sum(1 for p in cat_preds if p.correct)
        category_stats[cat] = {
            "total": len(cat_preds),
            "correct": cat_correct,
            "accuracy": (cat_correct / len(cat_preds)) if cat_preds else 0.0,
        }

    fallback_reasons = Counter(
        p.fallback_reason or "unknown" for p in predictions if p.fallback_used
    )
    fallback_count = sum(1 for p in predictions if p.fallback_used)

    latencies = [p.latency_seconds for p in predictions]
    misclassifications = [
        {
            "dev_id": p.dev_id,
            "category": p.category,
            "expected_type": p.expected_type,
            "predicted_type": p.predicted_type,
            "fallback_used": p.fallback_used,
            "fallback_reason": p.fallback_reason,
            "latency_seconds": round(p.latency_seconds, 4),
            "message_preview": p.message_preview,
        }
        for p in predictions
        if not p.correct
    ]

    return {
        "total": total,
        "correct": correct,
        "accuracy": accuracy,
        "macro_f1": macro_f1,
        "per_class": per_class,
        "confusion_matrix": matrix,
        "category_accuracy": category_stats,
        "fallback_count": fallback_count,
        "fallback_reasons": dict(sorted(fallback_reasons.items())),
        "latency": compute_latency_stats(latencies),
        "misclassifications": misclassifications,
    }


def _preview(message: str, max_chars: int = 80) -> str:
    clean = " ".join(message.split())
    return clean if len(clean) <= max_chars else clean[: max_chars - 3] + "..."


def run_evaluation(
    examples: list[DevExample],
    *,
    classifier_fn: Callable[..., ClassificationOutcome] = classify_complaint,
    client: httpx.Client | None = None,
    warmup_message: str | None = None,
) -> dict[str, Any]:
    """Run one unmeasured warmup call (if provided) and evaluate all examples sequentially."""
    owns_client = client is None
    active_client = (
        httpx.Client(timeout=settings.ollama_timeout_seconds)
        if owns_client
        else client
    )
    try:
        warmup_info: dict[str, Any] | None = None
        if warmup_message is not None:
            t0 = time.perf_counter()
            warmup_outcome = classifier_fn(warmup_message, client=active_client)
            warmup_elapsed = time.perf_counter() - t0
            warmup_info = {
                "duration_seconds": warmup_elapsed,
                "predicted_type": warmup_outcome.result.complaint_type,
                "classification_source": warmup_outcome.classification_source,
                "fallback_used": warmup_outcome.fallback_used,
                "fallback_reason": warmup_outcome.fallback_reason,
            }

        predictions: list[ExamplePrediction] = []
        for ex in examples:
            # STRICT LEAKAGE BOUNDARY: pass ONLY `ex.message` to the classifier.
            t0 = time.perf_counter()
            outcome = classifier_fn(ex.message, client=active_client)
            elapsed = time.perf_counter() - t0

            predicted_type = outcome.result.complaint_type
            predictions.append(
                ExamplePrediction(
                    dev_id=ex.dev_id,
                    category=ex.category,
                    expected_type=ex.expected_type,
                    predicted_type=predicted_type,
                    correct=(predicted_type == ex.expected_type),
                    classification_source=outcome.classification_source,
                    fallback_used=outcome.fallback_used,
                    fallback_reason=outcome.fallback_reason,
                    latency_seconds=elapsed,
                    message_preview=_preview(ex.message),
                )
            )
    finally:
        if owns_client:
            active_client.close()

    metrics = compute_metrics(predictions)
    return {
        "model_config": {
            "ollama_base_url": settings.ollama_base_url,
            "ollama_model": settings.ollama_model,
            "ollama_think": settings.ollama_think,
            "ollama_temperature": settings.ollama_temperature,
            "ollama_num_ctx": settings.ollama_num_ctx,
            "ollama_timeout_seconds": settings.ollama_timeout_seconds,
        },
        "warmup": warmup_info,
        "metrics": metrics,
        "per_example": [
            {
                "dev_id": p.dev_id,
                "category": p.category,
                "expected_type": p.expected_type,
                "predicted_type": p.predicted_type,
                "correct": p.correct,
                "classification_source": p.classification_source,
                "fallback_used": p.fallback_used,
                "fallback_reason": p.fallback_reason,
                "latency_seconds": round(p.latency_seconds, 4),
            }
            for p in predictions
        ],
    }


def format_report(report: dict[str, Any], *, dataset_path: Path) -> str:
    cfg = report["model_config"]
    m = report["metrics"]
    lat = m["latency"]
    lines: list[str] = []

    lines.append("=" * 78)
    lines.append("ReclaimCX — LLM Complaint Classifier Evaluation (Dev Set)")
    lines.append("=" * 78)
    lines.append(f"Dataset       : {dataset_path}")
    lines.append(
        f"Model Config  : {cfg['ollama_model']} @ {cfg['ollama_base_url']} "
        f"(think={cfg['ollama_think']}, temp={cfg['ollama_temperature']}, "
        f"num_ctx={cfg['ollama_num_ctx']}, timeout={cfg['ollama_timeout_seconds']}s)"
    )

    warmup = report["warmup"]
    if warmup is not None:
        lines.append(
            f"Warmup (unmeasured): {warmup['duration_seconds']:.3f}s "
            f"(pred={warmup['predicted_type']}, source={warmup['classification_source']}, "
            f"fallback={warmup['fallback_used']})"
        )

    lines.append("")
    lines.append(f"Overall Accuracy : {m['correct']}/{m['total']} ({m['accuracy']:.4f})")
    lines.append(f"Macro-F1         : {m['macro_f1']:.4f}")
    lines.append(f"Fallbacks Used   : {m['fallback_count']} ({m['fallback_reasons']})")

    lines.append("")
    lines.append("Per-Class Metrics:")
    lines.append(f"  {'Label':<14} {'Support':>7} {'Pred':>6} {'TP':>4} {'Prec':>8} {'Recall':>8} {'F1':>8}")
    lines.append("  " + "-" * 60)
    for label in LABELS:
        c = m["per_class"][label]
        lines.append(
            f"  {label:<14} {c['support']:>7} {c['predicted']:>6} {c['tp']:>4} "
            f"{c['precision']:>8.4f} {c['recall']:>8.4f} {c['f1']:>8.4f}"
        )

    lines.append("")
    lines.append("Confusion Matrix (rows=expected, cols=predicted):")
    short = {
        "delayed": "del",
        "damaged": "dmg",
        "missing_item": "mis",
        "wrong_item": "wrg",
        "refund_delay": "ref",
        "unclear": "unc",
    }
    corner = r"exp \ pred"
    header = f"  {corner:<14}" + "".join(f"{short[lbl]:>6}" for lbl in LABELS)
    lines.append(header)
    lines.append("  " + "-" * (14 + 6 * len(LABELS)))
    for exp in LABELS:
        row_str = f"  {exp:<14}" + "".join(
            f"{m['confusion_matrix'][exp][pred]:>6}" for pred in LABELS
        )
        lines.append(row_str)

    lines.append("")
    lines.append("Diagnostic Category Accuracy:")
    for cat, stats in m["category_accuracy"].items():
        lines.append(
            f"  {cat:<12}: {stats['correct']}/{stats['total']} ({stats['accuracy']:.4f})"
        )

    lines.append("")
    lines.append("Latency Statistics (seconds, excluding warmup):")
    lines.append(
        f"  count={lat['count']}  min={lat['min_seconds']:.3f}s  "
        f"mean={lat['mean_seconds']:.3f}s  median={lat['median_seconds']:.3f}s  "
        f"p95={lat['p95_seconds']:.3f}s  max={lat['max_seconds']:.3f}s  "
        f"total={lat['total_seconds']:.3f}s  >10s={lat['exceeding_10s']}"
    )

    lines.append("")
    lines.append("Per-Example Results:")
    lines.append(f"  {'ID':>3} {'Cat':<10} {'Expected':<13} {'Predicted':<13} {'OK':<4} {'Src':<8} {'Time(s)':>8}")
    lines.append("  " + "-" * 65)
    for row in report["per_example"]:
        ok_mark = "YES" if row["correct"] else "NO"
        fb_tag = f"fb:{row['fallback_reason']}" if row["fallback_used"] else row["classification_source"]
        lines.append(
            f"  {row['dev_id']:>3} {row['category']:<10} {row['expected_type']:<13} "
            f"{row['predicted_type']:<13} {ok_mark:<4} {fb_tag:<8} {row['latency_seconds']:>8.3f}"
        )

    lines.append("")
    mis = m["misclassifications"]
    lines.append(f"Misclassifications ({len(mis)}):")
    if not mis:
        lines.append("  None.")
    else:
        for item in mis:
            fb_note = f" [fallback: {item['fallback_reason']}]" if item["fallback_used"] else ""
            lines.append(
                f"  - dev_id={item['dev_id']} ({item['category']}): "
                f"expected={item['expected_type']} predicted={item['predicted_type']} "
                f"({item['latency_seconds']:.3f}s){fb_note} | {item['message_preview']}"
            )

    lines.append("=" * 78)
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate the Ollama complaint classifier on data/dev/dev_complaints.csv."
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DEV_CSV,
        help="Path to dev CSV (default: data/dev/dev_complaints.csv). data/eval/ is rejected.",
    )
    parser.add_argument(
        "--min-macro-f1",
        type=float,
        default=None,
        help="Optional threshold; exit 1 if macro-F1 is below this value (e.g. 0.85).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write full evaluation report as JSON.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    examples = load_dev_dataset(args.dataset, expected_count=EXPECTED_DEV_ROW_COUNT)
    report = run_evaluation(
        examples,
        warmup_message=examples[0].message,
    )
    print(format_report(report, dataset_path=args.dataset))

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    macro_f1 = report["metrics"]["macro_f1"]
    if args.min_macro_f1 is not None and macro_f1 < args.min_macro_f1:
        print(
            f"Macro-F1 {macro_f1:.4f} is below required threshold {args.min_macro_f1:.4f}.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
