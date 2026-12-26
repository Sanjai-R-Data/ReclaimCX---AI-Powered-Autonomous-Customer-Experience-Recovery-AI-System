"""Independent 100-case evaluation harness for the deterministic policy engine.

Reads data/eval/test_complaints.csv and PostgreSQL facts (read-only).
Expected labels (expected_actions, expected_human, reason) are NEVER passed
into load_facts() or decide(); they are compared only after decide() returns.
"""

from __future__ import annotations

import csv
import sys
from datetime import date
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.config import settings
from backend.app.policy import decide, load_facts

EVAL_CSV = ROOT / "data" / "eval" / "test_complaints.csv"


def _parse_bool(raw: str) -> bool:
    normalized = raw.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"Invalid boolean value: {raw!r}")


def _parse_actions(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    return sorted(part.strip() for part in text.split(";") if part.strip())


def main() -> int:
    with EVAL_CSV.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    total = len(rows)
    matched = 0
    mismatches: list[dict] = []

    with psycopg.connect(settings.database_url.get_secret_value(), connect_timeout=5) as conn:
        for row in rows:
            # --- Runtime inputs ONLY (never expected_actions, expected_human, or reason) ---
            case_id = int(row["case_id"])
            complaint_date = date.fromisoformat(row["complaint_date"].strip())
            customer_id = int(row["customer_id"])
            order_id = int(row["order_id"])
            raw_item_id = row["order_item_id"].strip()
            order_item_id = int(raw_item_id) if raw_item_id else None
            supplied_complaint_type = row["expected_type"].strip()
            has_photo = _parse_bool(row["has_photo"])

            facts = load_facts(
                conn,
                customer_id=customer_id,
                order_id=order_id,
                order_item_id=order_item_id,
                complaint_type=supplied_complaint_type,
                complaint_date=complaint_date,
                has_photo=has_photo,
            )
            decision = decide(facts)

            # --- Post-hoc comparison against expected labels ---
            expected_actions = _parse_actions(row["expected_actions"])
            expected_human = _parse_bool(row["expected_human"])
            predicted_actions = sorted(a.action_type for a in decision.actions)
            predicted_human = decision.needs_human

            if predicted_actions == expected_actions and predicted_human == expected_human:
                matched += 1
            else:
                mismatches.append(
                    {
                        "case_id": case_id,
                        "type": supplied_complaint_type,
                        "order_id": order_id,
                        "order_status": facts.order_status,
                        "promised_date": facts.promised_date,
                        "delivered_date": facts.delivered_date,
                        "has_photo": facts.has_photo,
                        "stock": facts.product_stock,
                        "has_failed_payment": facts.has_failed_payment,
                        "pending_refund_count": facts.pending_refund_count,
                        "pending_refund_amount": facts.pending_refund_amount,
                        "pending_refund_date": facts.pending_refund_requested_date,
                        "other_refunds_90d": facts.other_refunds_in_90d,
                        "expected_actions": expected_actions,
                        "predicted_actions": predicted_actions,
                        "expected_human": expected_human,
                        "predicted_human": predicted_human,
                        "outcome": decision.outcome.value,
                        "predicted_reason": decision.reason,
                        "expected_reason": row["reason"],
                    }
                )

    print(f"Policy evaluation complete: {matched}/{total} cases matched.")
    if mismatches:
        print(f"Mismatches ({len(mismatches)}):")
        for m in mismatches:
            print("-" * 72)
            for k, v in m.items():
                print(f"  {k}: {v}")
        return 1
    print("All 100/100 cases matched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
