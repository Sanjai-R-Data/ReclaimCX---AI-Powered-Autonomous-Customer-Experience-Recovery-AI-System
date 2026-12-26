#!/usr/bin/env python3
"""Deterministic synthetic data generator for the e-commerce recovery schema.

Usage:
    pip install Faker
    python generate_data.py --output-dir generated_data

The supplied schema.sql is never modified. The independent CSV self-check runs
before output is accepted and exits non-zero if any invariant fails.
"""
from __future__ import annotations

import argparse
import csv
import random
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from faker import Faker

SEED = 20261201
REFERENCE_DATE = date(2026, 12, 1)
fake = Faker("en_IN")
Faker.seed(SEED)
random.seed(SEED)
RNG = random.Random(SEED)

TABLE_COLUMNS = {
    "customers": ["id", "name", "email", "password_hash"],
    "staff": ["id", "name", "email", "password_hash"],
    "products": ["id", "name", "price", "stock"],
    "orders": ["id", "customer_id", "status", "ordered_at", "promised_date", "delivered_at"],
    "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
    "payments": ["id", "order_id", "amount", "status", "paid_at"],
    "refunds": ["id", "payment_id", "amount", "status", "requested_at", "completed_at"],
    "policy_rules": ["id", "complaint_type", "min_days", "max_days", "action", "coupon_amount", "needs_photo", "needs_human"],
    "complaints": ["id", "customer_id", "order_id", "order_item_id", "message", "photo_path", "complaint_type", "sentiment", "urgency", "status", "created_at"],
    "recovery_actions": ["id", "complaint_id", "policy_rule_id", "action_type", "amount", "reason", "status", "reviewed_by", "created_at"],
    "feedback": ["id", "complaint_id", "resolved", "rating", "comment", "created_at"],
    "audit_log": ["id", "complaint_id", "step", "details", "created_at"],
}
TEST_COLUMNS = ["case_id", "complaint_date", "customer_id", "order_id", "order_item_id", "message", "has_photo", "expected_type", "expected_actions", "expected_human", "reason"]
POLICY_SPEC = [
    ("delayed", 1, 3, "apology", None, False, False),
    ("delayed", 1, 3, "priority_ticket", None, False, False),
    ("delayed", 4, None, "coupon", Decimal("100.00"), False, False),
    ("delayed", 4, None, "priority_ticket", None, False, False),
    ("damaged", 0, 7, "replacement", None, True, True),
    ("missing_item", 0, 3, "reship", None, False, True),
    ("wrong_item", 0, 7, "replacement", None, False, False),
    ("refund_delay", 8, None, "priority_ticket", None, False, False),
]
PRODUCT_NAMES = [
    "Wireless Earbuds", "Cotton T-Shirt", "Steel Water Bottle", "Bluetooth Speaker",
    "Running Shoes", "Laptop Stand", "Phone Case", "Mixer Grinder", "Desk Lamp",
    "Travel Backpack", "Smart Watch", "USB-C Hub", "Bedsheet Set", "Pressure Cooker",
    "Keyboard", "Wireless Mouse", "Sunglasses", "Power Bank", "Air Fryer", "Yoga Mat",
]
STAFF_NAMES = ["Aarav Sharma", "Diya Iyer", "Kabir Nair", "Ananya Reddy", "Vihaan Patel"]


def money(v: Any) -> str:
    return f"{Decimal(str(v)).quantize(Decimal('0.01')):.2f}"


def dt_text(d: date, hour: int = 12, minute: int = 0) -> str:
    return datetime.combine(d, time(hour, minute), tzinfo=timezone.utc).isoformat(timespec="seconds")


def dt_date(s: str | None) -> date | None:
    return datetime.fromisoformat(s).date() if s else None


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="raise")
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in columns})


def make_load_sql() -> str:
    # Parent tables precede child tables. Empty CSV fields are explicitly NULL.
    order = list(TABLE_COLUMNS)
    lines = [
        "-- Run from this directory after applying schema.sql.",
        "-- Empty CSV fields are loaded as SQL NULL.",
        "BEGIN;",
    ]
    for table in order:
        cols = ", ".join(TABLE_COLUMNS[table])
        lines.append(f"\\copy {table} ({cols}) FROM '{table}.csv' WITH (FORMAT csv, HEADER true, NULL '')")
    lines.append("")
    for table in order:
        lines.append(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {table}), 1), "
            f"EXISTS (SELECT 1 FROM {table}));"
        )
    lines += ["COMMIT;", ""]
    return "\n".join(lines)


def message_for(kind: str, n: int, product: str, order_id: int, style: int) -> str:
    """Produce varied natural language; dynamic facts always come from records."""
    forms = {
        "delayed": [
            f"Hello, the {product} has not reached me as promised. Could you check order {order_id}?",
            f"This wait is frustrating. I need a proper update for order {order_id}, please.",
            f"Hi team, tracking has not moved and I am still waiting for my parcel. Ref {order_id}.",
            f"Order {order_id} is taking too long yaar; kindly tell me when it will arrive.",
            f"No delivery yet for my purchase. Please look into this instead of closing the ticket.",
            f"I was expecting the parcel already. Can someone from delivery support call me?",
        ],
        "damaged": [
            f"The {product} reached me in a damaged condition. Please review the attached evidence for order {order_id}.",
            f"I opened the package and found the item cracked. This is disappointing; please help.",
            f"Hi, the product is not usable after transit. Kindly arrange an inspection for ref {order_id}.",
            f"Item toot gaya hai during delivery. Photo share panniruken; please check.",
            f"The outer parcel looked fine but the {product} inside is broken. What is the next step?",
            f"Not acceptable at all. I received a damaged purchase under order {order_id}.",
        ],
        "missing_item": [
            f"My parcel arrived, but one of the ordered items is not inside. Please verify order {order_id}.",
            f"I received only part of the package. Can you check what happened to the remaining item?",
            f"The package was delivered but the contents are incomplete. Kindly assist.",
            f"One item kammi ah irukku in the parcel. Please check the packing details.",
            f"I checked the box twice and the {product} is missing. Please advise.",
            f"Could you investigate the short shipment for order {order_id}? Thanks.",
        ],
        "wrong_item": [
            f"The parcel contains a different product from what I selected. Please check order {order_id}.",
            f"I did not order this item. The product received does not match my purchase.",
            f"Wrong product sent. Please arrange the correct one without making me repeat the details.",
            f"Enakku vera item vandhirukku; kindly verify the order contents.",
            f"The {product} I received is not the one shown in my order summary.",
            f"This is the incorrect item, please help me sort out order {order_id}.",
        ],
        "refund_delay": [
            f"The amount for order {order_id} is still not back in my account. Please check with finance.",
            f"I have been waiting for the refund update. Kindly confirm its current status.",
            f"Refund not credited yet, even after waiting. Can you please look into it?",
            f"Money innum varala. Please check the refund status for my order.",
            f"Could you share why the refund is still pending for reference {order_id}?",
            f"This is taking longer than expected. I need an update on the returned amount.",
        ],
        "unclear": [
            f"There is something wrong with my recent purchase, but I am not sure how to explain it. Ref {order_id}.",
            f"Please call me about this order. I need some help understanding what happened.",
            f"I am unhappy with the experience and would like someone to review it.",
            f"Order issue hai, not sure what went wrong. Can a person help me?",
            f"Can you please look at my order and tell me what I should do next?",
            f"Something seems off with this purchase. I would appreciate some assistance.",
        ],
    }
    followups = {
        "delayed": [
            "The tracking page has not given me a useful update.",
            "I have planned around the promised date, so this is causing trouble.",
            "Even a realistic delivery estimate would help me plan.",
            "I checked the address and contact details in my account already.",
            "Please do not mark this resolved until I receive a clear update.",
            "A quick check with the delivery team would be appreciated.",
        ],
        "damaged": [
            "Please let me know whether the item can be inspected before a decision.",
            "I expected the product to arrive in usable condition.",
            "Kindly explain how the replacement or refund review will work.",
            "I can provide more details if the support team needs them.",
            "The condition on arrival is not what I paid for.",
            "Please keep the request open until the issue is reviewed.",
        ],
        "missing_item": [
            "Please compare the packed quantity with the items on my order summary.",
            "I would rather receive the missing part than place the order again.",
            "Could the packing team verify the parcel before you update me?",
            "I have checked the box carefully and still cannot find it.",
            "Please tell me what information is needed to confirm the shortage.",
            "I hope this can be sorted without another long wait.",
        ],
        "wrong_item": [
            "Please compare the received product with the item listed on the invoice.",
            "I would like the correct product, not another unrelated option.",
            "The order details in my account should show what I selected.",
            "Kindly check the dispatch record before closing this request.",
            "I am happy to return the incorrect product if required.",
            "Please explain the next step for getting the right item.",
        ],
        "refund_delay": [
            "The original payment details should help your finance team trace it.",
            "Please confirm whether the transfer has actually been initiated.",
            "I need to know if any further action is required from my side.",
            "A status update would be better than having to contact support again.",
            "Kindly check the transaction rather than asking me to wait again.",
            "Please share a clear timeline for the pending amount.",
        ],
        "unclear": [
            "I am not certain whether the issue is with dispatch, the item, or the payment.",
            "Could someone review the order and ask me the right questions?",
            "I do not want to choose the wrong complaint option by guessing.",
            "Please help me understand what information you need first.",
            "A person may be able to understand the situation better than I can explain it here.",
            "I can share more context after someone checks the order details.",
        ],
    }
    text = forms[kind][(n + style) % len(forms[kind])]
    followup = followups[kind][(n * 3 + style) % len(followups[kind])]
    return text + " " + followup + f" (Order reference {order_id}.)"


def make_order(oid: int, cid: int, status: str, ordered: date, promised: date, delivered: date | None) -> dict[str, Any]:
    return {"id": oid, "customer_id": cid, "status": status, "ordered_at": dt_text(ordered, 9 + oid % 8, oid % 60),
            "promised_date": promised.isoformat(), "delivered_at": dt_text(delivered, 16, oid % 60) if delivered else None}


def add_order_item(oid: int, item_id: int, product_id: int, qty: int, unit: Decimal) -> dict[str, Any]:
    return {"id": item_id, "order_id": oid, "product_id": product_id, "quantity": qty, "unit_price": money(unit)}


def build_dataset() -> dict[str, Any]:
    data: dict[str, Any] = {t: [] for t in TABLE_COLUMNS}
    for i in range(1, 501):
        data["customers"].append({"id": i, "name": fake.name(), "email": f"customer{i:04d}@example.com", "password_hash": "FAKE_NOT_A_REAL_PASSWORD_HASH"})
    for i, name in enumerate(STAFF_NAMES, 1):
        data["staff"].append({"id": i, "name": name, "email": f"staff{i:02d}@example.com", "password_hash": "FAKE_NOT_A_REAL_PASSWORD_HASH"})
    for i in range(1, 101):
        pname = f"{PRODUCT_NAMES[(i-1) % len(PRODUCT_NAMES)]} {(i-1)//len(PRODUCT_NAMES)+1}"
        price = Decimal([199, 349, 599, 899, 1299, 1899, 2499, 3299][(i-1) % 8])
        data["products"].append({"id": i, "name": pname, "price": money(price), "stock": 0 if i % 11 == 0 else 20 + i % 70})

    # Reserve orders 1901-2000 exclusively for the 100 independent test cases.
    test_specs: list[tuple[str, int, int, bool, str]] = []
    test_specs += [("delayed", d, 0, False, "") for d in (1, 3, 4, 10) for _ in range(3)]
    test_specs += [("delayed", d, 1, False, "") for d in (1, 2, 3)]  # three shipped and late
    test_specs += [("delayed", 0, 0, False, "") for _ in range(2)]  # two delivered, not late
    test_specs += [("delayed", 0, 2, False, "") ]  # delivered status with no timestamp
    test_specs += [("damaged", d, 1, True, "") for d in (0, 1, 2, 3, 5, 7)]
    test_specs += [("damaged", d, 1, False, "") for d in (0, 1, 2, 4, 6, 7)]
    test_specs += [("damaged", d, 1, True, "") for d in (8, 9, 10, 12, 15, 20)]
    test_specs += [("missing_item", d, 1, False, "") for d in (0, 1, 1, 2, 2, 3, 0, 1, 2, 3, 0, 3)]
    test_specs += [("missing_item", d, 1, False, "") for d in (4, 5, 6, 7, 8, 10)]
    test_specs += [("wrong_item", d, 1, False, "stock") for d in (0, 1, 2, 3, 5, 7)]
    test_specs += [("wrong_item", d, 1, False, "out_low") for d in (0, 1, 3, 7)]
    test_specs += [("wrong_item", d, 1, False, "out_high") for d in (1, 3, 7)]
    test_specs += [("wrong_item", d, 1, False, "stock") for d in (8, 9, 10, 12, 15)]
    # Refund delay: 8 ordinary eligible, 5 <=7 days, 3 third claims, 2 >₹2,000.
    test_specs += [("refund_delay", d, 1, False, "ordinary") for d in (8, 9, 10, 12, 15, 20, 30, 40)]
    test_specs += [("refund_delay", d, 1, False, "short_pending") for d in (3, 5, 6, 7, 7)]
    test_specs += [("refund_delay", d, 1, False, "third_claim") for d in (8, 9, 12)]
    test_specs += [("refund_delay", d, 1, False, "high_refund") for d in (8, 10)]
    test_specs += [("unclear", 0, 1, False, "") for _ in range(10)]
    assert len(test_specs) == 100, len(test_specs)

    orders: dict[int, dict[str, Any]] = {}
    items_by_order: dict[int, list[dict[str, Any]]] = defaultdict(list)
    totals: dict[int, Decimal] = {}
    next_item_id = 1
    test_case_order_meta: dict[int, dict[str, Any]] = {}

    # Historical orders (1-1900), with a realistic spread of dates/statuses.
    third_claim_customer_ids = [490, 491, 492]
    for oid in range(1, 1901):
        if oid <= 6:
            cid = third_claim_customer_ids[(oid-1)//2]
        else:
            cid = RNG.randint(1, 489)
        ordered = REFERENCE_DATE - timedelta(days=RNG.randint(35, 360))
        promised = ordered + timedelta(days=RNG.randint(2, 7))
        status = RNG.choices(["delivered", "shipped", "placed", "cancelled"], [88, 7, 3, 2])[0]
        late = RNG.choice([0, 0, 1, 2, 3, 4, 5, 8])
        delivered = promised + timedelta(days=late) if status == "delivered" else None
        if oid <= 15:
            status, delivered = "delivered", None  # explicit data-quality conflict
        if 16 <= oid <= 30:
            status, delivered = "shipped", None
        orders[oid] = make_order(oid, cid, status, ordered, promised, delivered)

    # Test orders have exact scenario-controlled records.
    for index, spec in enumerate(test_specs, 1):
        kind, day_count, mode, photo, variant = spec
        oid = 1900 + index
        if kind == "delayed":
            promised = REFERENCE_DATE - timedelta(days=(day_count if mode != 2 else 2))
            if mode == 1:  # shipped, not delivered: lateness measured at complaint date
                status, delivered = "shipped", None
            elif mode == 2:
                status, delivered = "delivered", None
            else:
                status = "delivered"
                delivered = promised + timedelta(days=day_count)
            ordered = promised - timedelta(days=4)
        elif kind in ("damaged", "missing_item", "wrong_item"):
            delivered = REFERENCE_DATE - timedelta(days=day_count)
            promised = delivered - timedelta(days=3)
            ordered = promised - timedelta(days=4)
            status = "delivered"
        elif kind == "refund_delay":
            pending_days = day_count
            delivered = REFERENCE_DATE - timedelta(days=max(12, pending_days + 3))
            promised = delivered - timedelta(days=3)
            ordered = promised - timedelta(days=5)
            status = "delivered"
        else:
            delivered = REFERENCE_DATE - timedelta(days=5)
            promised = delivered - timedelta(days=3)
            ordered = promised - timedelta(days=5)
            status = "delivered"
        # Each test case has its own order; the three third-claim cases share one customer.
        if variant == "third_claim":
            cid = third_claim_customer_ids[index - 1 - (18+18+18+18+8+5)]
        else:
            cid = 300 + index
            if cid > 489:
                cid = 100 + index
        orders[oid] = make_order(oid, cid, status, ordered, promised, delivered)
        test_case_order_meta[oid] = {"kind": kind, "day_count": day_count, "photo": photo, "variant": variant, "case_id": index}

    # Items: test cases use controlled product availability and item value.
    for oid in range(1, 2001):
        n = RNG.randint(1, 3) if oid <= 1900 else 1
        order_total = Decimal("0.00")
        for j in range(n):
            if oid > 1900:
                meta = test_case_order_meta[oid]
                variant = meta["variant"]
                if meta["kind"] == "wrong_item" and variant == "out_low":
                    pid, qty, unit = 11, 1, Decimal("899.00")
                    data["products"][pid-1]["stock"] = 0
                elif meta["kind"] == "wrong_item" and variant == "out_high":
                    pid, qty, unit = 12, 1, Decimal("2499.00")
                    data["products"][pid-1]["stock"] = 0
                elif meta["kind"] == "refund_delay" and variant == "high_refund":
                    pid, qty, unit = 13, 1, Decimal("2499.00")
                else:
                    pid, qty = 20 + (oid % 60), 1
                    unit = Decimal(data["products"][pid-1]["price"])
                    if unit > 2000:
                        unit = Decimal("1299.00")
                data["products"][pid-1]["price"] = money(unit)
                if not (meta["kind"] == "wrong_item" and variant in ("out_low", "out_high")):
                    data["products"][pid-1]["stock"] = max(1, int(data["products"][pid-1]["stock"]))
            else:
                pid = RNG.randint(1, 100)
                qty = RNG.randint(1, 2)
                unit = Decimal(data["products"][pid-1]["price"])
            row = add_order_item(oid, next_item_id, pid, qty, unit)
            data["order_items"].append(row)
            items_by_order[oid].append(row)
            order_total += unit * qty
            next_item_id += 1
        totals[oid] = order_total

    # Payments are exactly one per order and equal the complete basket total.
    for oid in range(1, 2001):
        order = orders[oid]
        failed = (oid % 97 == 0 and order["status"] in ("shipped", "delivered")) or (16 <= oid <= 30)
        if oid > 1900:
            failed = False  # no test case except the explicit missing-delivery record is a payment conflict
        status = "failed" if failed else "paid"
        ordered_dt = dt_date(order["ordered_at"])
        paid = None if failed else dt_text(ordered_dt + timedelta(days=1), 10, oid % 60)
        # Payment must precede delivery; historical order dates are sufficiently old.
        delivered_dt = dt_date(order["delivered_at"])
        if paid and delivered_dt and dt_date(paid) > delivered_dt:
            paid = dt_text(ordered_dt, 11, oid % 60)
        data["payments"].append({"id": oid, "order_id": oid, "amount": money(totals[oid]), "status": status, "paid_at": paid})

    # 200 refunds. First six create the two-prior-refund histories for test customers 490-492.
    refund_id = 1
    for oid in range(1, 7):
        data["refunds"].append({"id": refund_id, "payment_id": oid, "amount": money(min(totals[oid], Decimal("500.00"))),
                                 "status": "completed", "requested_at": dt_text(REFERENCE_DATE-timedelta(days=35 + (oid % 3)), 13),
                                 "completed_at": dt_text(REFERENCE_DATE-timedelta(days=33 + (oid % 3)), 14)})
        refund_id += 1
    eligible_orders = [oid for oid in range(7, 1901) if data["payments"][oid-1]["status"] == "paid"]
    RNG.shuffle(eligible_orders)
    for oid in eligible_orders[:194]:
        req = max(dt_date(orders[oid]["ordered_at"]) + timedelta(days=2), REFERENCE_DATE - timedelta(days=60 + oid % 25))
        amount = min(totals[oid], max(Decimal("50.00"), (totals[oid] * Decimal("0.25")).quantize(Decimal("0.01"))))
        status = ("pending", "completed", "failed")[(oid + refund_id) % 3]
        completed = dt_text(req + timedelta(days=2), 15) if status == "completed" else None
        data["refunds"].append({"id": refund_id, "payment_id": oid, "amount": money(amount), "status": status,
                                 "requested_at": dt_text(req, 12), "completed_at": completed})
        refund_id += 1
    assert len(data["refunds"]) == 200

    # Refund-delay test cases need a refund record on their own order with the exact pending age.
    for oid, meta in test_case_order_meta.items():
        if meta["kind"] != "refund_delay":
            continue
        age = meta["day_count"]
        req = REFERENCE_DATE - timedelta(days=age)
        item = items_by_order[oid][0]
        refund_amount = Decimal(item["unit_price"]) * item["quantity"]
        # Replace the last 18 ordinary historical refunds with the test-specific rows to keep ~200 total.
        # We append test refunds and later trim non-reserved historical rows.
        data["refunds"].append({"id": refund_id, "payment_id": oid, "amount": money(refund_amount), "status": "pending",
                                 "requested_at": dt_text(req, 12), "completed_at": None})
        refund_id += 1
    # Keep exactly 200: retain all 18 test refund rows and six third-claim history rows.
    test_refund_rows = [r for r in data["refunds"] if r["payment_id"] > 1900]
    reserved_ids = {r["id"] for r in data["refunds"] if r["payment_id"] <= 6}
    historical_rest = [r for r in data["refunds"] if r["payment_id"] <= 1900 and r["id"] not in reserved_ids]
    data["refunds"] = sorted([r for r in data["refunds"] if r["id"] in reserved_ids] + historical_rest[:176] + test_refund_rows, key=lambda r: r["id"])
    # Renumber refund IDs after deterministic selection.
    for new_id, row in enumerate(data["refunds"], 1):
        row["id"] = new_id

    # Policy table exactly mirrors the agreed action rows.
    for i, (ctype, lo, hi, action, coupon, photo, human) in enumerate(POLICY_SPEC, 1):
        data["policy_rules"].append({"id": i, "complaint_type": ctype, "min_days": lo, "max_days": hi,
                                     "action": action, "coupon_amount": money(coupon) if coupon is not None else None,
                                     "needs_photo": str(photo).lower(), "needs_human": str(human).lower()})
    rule_id = {(r["complaint_type"], r["action"]): r["id"] for r in data["policy_rules"]}

    # Build a lookup of refunds by order, and past complaints with one complaint per order.
    refund_rows_by_order: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in data["refunds"]:
        payment = data["payments"][r["payment_id"]-1]
        refund_rows_by_order[payment["order_id"]].append(r)
    past_types = (["delayed"] * 65 + ["damaged"] * 60 + ["missing_item"] * 55 + ["wrong_item"] * 65 + ["refund_delay"] * 55)
    RNG.shuffle(past_types)
    used_orders = list(range(1, 301))
    action_id = 1
    for complaint_id, (oid, ctype) in enumerate(zip(used_orders, past_types), 1):
        order = orders[oid]
        item = items_by_order[oid][0]
        product = data["products"][item["product_id"]-1]["name"]
        promised = dt_date(order["promised_date"])
        delivered = dt_date(order["delivered_at"])
        # Pick a complaint date that is after order/payment and within reference date.
        if ctype == "delayed":
            complaint_date = min(REFERENCE_DATE, max(dt_date(order["ordered_at"]) + timedelta(days=8), (delivered or REFERENCE_DATE) + timedelta(days=1)))
        elif ctype in ("damaged", "missing_item", "wrong_item"):
            if delivered is None:
                # A missing delivery timestamp is deliberately a conflicting record.
                complaint_date = min(REFERENCE_DATE, max(dt_date(order["ordered_at"]) + timedelta(days=10), REFERENCE_DATE - timedelta(days=5)))
            else:
                max_age = {"damaged": 7, "missing_item": 3, "wrong_item": 7}[ctype]
                age = (complaint_id % (max_age + 5))
                complaint_date = min(REFERENCE_DATE, delivered + timedelta(days=age))
        else:
            candidates = refund_rows_by_order.get(oid, [])
            if candidates:
                ref = candidates[0]
                complaint_date = min(REFERENCE_DATE, dt_date(ref["requested_at"]) + timedelta(days=10))
            else:
                # Move to a refunded order with a real refund record.
                refunded_order = next((x for x in range(301, 1901) if refund_rows_by_order.get(x)), 1)
                oid = refunded_order
                order = orders[oid]
                item = items_by_order[oid][0]
                product = data["products"][item["product_id"]-1]["name"]
                ref = refund_rows_by_order[oid][0]
                complaint_date = min(REFERENCE_DATE, dt_date(ref["requested_at"]) + timedelta(days=10))
        # Keep the complaint after its order and paid transaction.
        complaint_date = max(complaint_date, dt_date(order["ordered_at"]) + timedelta(days=1))
        complaint_date = min(complaint_date, REFERENCE_DATE)
        has_photo = ctype == "damaged" and complaint_id % 3 != 0
        message = message_for(ctype, complaint_id, product, oid, complaint_id % 6)
        cid = order["customer_id"]
        data["complaints"].append({"id": complaint_id, "customer_id": cid, "order_id": oid, "order_item_id": item["id"],
                                   "message": message, "photo_path": f"uploads/history_{complaint_id}.jpg" if has_photo else None,
                                   "complaint_type": ctype, "sentiment": "negative" if complaint_id % 4 else "neutral",
                                   "urgency": "high" if complaint_id % 3 == 0 else "medium",
                                   "status": "open", "created_at": dt_text(complaint_date, 18, complaint_id % 60)})
        decision = derive_decision(ctype, order, item, data["products"], data["payments"][oid-1],
                                   refund_rows_by_order.get(oid, []), data["refunds"], data["payments"], orders,
                                   complaint_date, has_photo, cid)
        for atype in decision["actions"]:
            # Human-required proposals wait for approval; otherwise the simulated action is done.
            astatus = "pending_approval" if decision["human"] else "done"
            data["recovery_actions"].append({"id": action_id, "complaint_id": complaint_id,
                "policy_rule_id": rule_id.get((ctype, atype)) or rule_id.get((ctype, "replacement" if atype == "refund" else atype)),
                "action_type": atype, "amount": money(Decimal("100.00")) if atype == "coupon" else (money(Decimal(item["unit_price"]) * item["quantity"]) if atype == "refund" else None),
                "reason": decision["reason"], "status": astatus,
                "reviewed_by": None if astatus == "pending_approval" else RNG.randint(1, 5),
                "created_at": dt_text(complaint_date, 19, complaint_id % 60)})
            action_id += 1

    # Give ordinary test cases customers with fewer than two other recent refunds.
    # This prevents accidental third-claim escalation outside the scenarios specified.
    recent_refund_counts = Counter()
    for rf in data["refunds"]:
        rd = dt_date(rf["requested_at"])
        if rd and REFERENCE_DATE - timedelta(days=90) <= rd < REFERENCE_DATE:
            refund_order = data["payments"][int(rf["payment_id"])-1]["order_id"]
            recent_refund_counts[orders[refund_order]["customer_id"]] += 1
    safe_customer_ids = [cid for cid in range(1, 490) if recent_refund_counts[cid] < 2]
    RNG.shuffle(safe_customer_ids)
    safe_iter = iter(safe_customer_ids)
    for oid, meta in test_case_order_meta.items():
        if meta["variant"] != "third_claim":
            try:
                orders[oid]["customer_id"] = next(safe_iter)
            except StopIteration:
                raise RuntimeError("Not enough customers without a third-claim history for test cases")

    # Build 100 test rows using the exact case-controlled test order records.
    test_rows: list[dict[str, Any]] = []
    for oid, meta in test_case_order_meta.items():
        index = meta["case_id"]
        kind = meta["kind"]
        item = items_by_order[oid][0]
        product = data["products"][item["product_id"]-1]["name"]
        has_photo = bool(meta["photo"])
        # Every test message is distinct; wording and tone rotate naturally.
        msg = message_for(kind, index + 1000, product, oid, RNG.randrange(6))
        if kind == "unclear":
            msg = message_for("unclear", index + 1000, product, oid, RNG.randrange(6))
        test_rows.append({"case_id": index, "complaint_date": REFERENCE_DATE.isoformat(), "customer_id": orders[oid]["customer_id"],
                          "order_id": oid, "order_item_id": item["id"], "message": msg,
                          "has_photo": str(has_photo).lower(), "expected_type": kind,
                          "expected_actions": "", "expected_human": "false", "reason": ""})
    test_rows.sort(key=lambda x: x["case_id"])

    # Rebuild refund lookup after exact 200-row trimming.
    refund_rows_by_order = defaultdict(list)
    for r in data["refunds"]:
        refund_rows_by_order[data["payments"][r["payment_id"]-1]["order_id"]].append(r)
    for row in test_rows:
        oid = row["order_id"]
        order = orders[oid]
        item = next(x for x in items_by_order[oid] if x["id"] == row["order_item_id"])
        ctype = row["expected_type"]
        dec = derive_decision(ctype, order, item, data["products"], data["payments"][oid-1],
                              refund_rows_by_order.get(oid, []), data["refunds"], data["payments"], orders,
                              REFERENCE_DATE, row["has_photo"] == "true", row["customer_id"])
        row["expected_actions"] = ";".join(dec["actions"])
        row["expected_human"] = str(dec["human"]).lower()
        row["reason"] = dec["reason"]

    data["orders"] = list(orders.values())
    data["test_complaints"] = test_rows
    data["_orders"] = orders
    data["_items_by_order"] = items_by_order
    data["_totals"] = totals
    return data


def derive_decision(ctype: str, order: dict[str, Any], item: dict[str, Any], products: list[dict[str, Any]],
                    payment: dict[str, Any], refunds_for_order: list[dict[str, Any]], all_refunds: list[dict[str, Any]],
                    payments: list[dict[str, Any]], orders: dict[int, dict[str, Any]], complaint_date: date,
                    has_photo: bool, customer_id: int) -> dict[str, Any]:
    """Generation-side policy evaluator. The CSV self-check below is separate."""
    delivered = dt_date(order["delivered_at"])
    promised = dt_date(order["promised_date"])
    value = Decimal(item["unit_price"]) * int(item["quantity"])
    conflict = (order["status"] == "delivered" and delivered is None) or (payment["status"] == "failed" and order["status"] in ("shipped", "delivered"))
    prior_refunds = 0
    for r in all_refunds:
        p = payments[int(r["payment_id"])-1]
        ro = orders[int(p["order_id"])]
        if ro["customer_id"] == customer_id and int(r["payment_id"]) != int(payment["id"]):
            rd = dt_date(r["requested_at"])
            if rd and complaint_date - timedelta(days=90) <= rd < complaint_date:
                prior_refunds += 1
    third_claim = prior_refunds >= 2
    actions: list[str] = []
    why = ""
    if ctype == "unclear":
        return {"actions": [], "human": True, "reason": "Unclear complaint; route to a human without an automatic action."}
    if conflict:
        return {"actions": [], "human": True, "reason": "Missing or conflicting order/payment records require human review."}
    if ctype == "delayed":
        late = ((delivered if delivered else complaint_date) - promised).days
        if 1 <= late <= 3:
            actions = ["apology", "priority_ticket"]
            why = f"Delivery is {late} calendar day(s) late; the 1-3 day policy applies."
        elif late >= 4:
            actions = ["coupon", "priority_ticket"]
            why = f"Delivery is {late} calendar day(s) late; the 4+ day policy applies with a ₹100 coupon."
        else:
            return {"actions": [], "human": True, "reason": "Delivery is not late; no delayed-delivery rule applies."}
    elif ctype in ("damaged", "missing_item", "wrong_item"):
        if delivered is None:
            return {"actions": [], "human": True, "reason": "Delivery date is unavailable; eligibility cannot be verified."}
        age = (complaint_date - delivered).days
        limit = {"damaged": 7, "missing_item": 3, "wrong_item": 7}[ctype]
        if age < 0 or age > limit:
            return {"actions": [], "human": True, "reason": f"Claim is outside the inclusive {limit}-day window."}
        if ctype == "damaged":
            if not has_photo:
                return {"actions": [], "human": True, "reason": "Damage claim is within 7 days but has no photo; human review is required."}
            actions = ["refund" if int(products[item["product_id"]-1]["stock"]) == 0 else "replacement"]
            why = "Damage claim is in-window with photo; human approval is required before the proposed resolution."
        elif ctype == "missing_item":
            actions = ["reship"]
            why = "Missing-item claim is within 0-3 days; human confirmation is required before reshipment."
        else:
            actions = ["refund" if int(products[item["product_id"]-1]["stock"]) == 0 else "replacement"]
            why = "Wrong-item claim is within 0-7 days; out-of-stock items use a refund instead of replacement."
    elif ctype == "refund_delay":
        if not refunds_for_order:
            return {"actions": [], "human": True, "reason": "No refund record exists; refund status cannot be verified."}
        ref = max(refunds_for_order, key=lambda x: x["id"])
        pending_days = (complaint_date - dt_date(ref["requested_at"])).days
        if ref["status"] != "pending":
            return {"actions": [], "human": True, "reason": "Refund is not pending; the refund-delay rule does not apply."}
        if pending_days <= 7:
            return {"actions": [], "human": True, "reason": f"Refund has been pending {pending_days} days; the rule starts at 8 days."}
        actions = ["priority_ticket"]
        why = f"Refund has been pending {pending_days} calendar days; priority ticket to finance."
    else:
        return {"actions": [], "human": True, "reason": "Complaint type is outside the policy rules."}
    human = (ctype in ("damaged", "missing_item") or (("refund" in actions or ctype == "refund_delay") and value > Decimal("2000.00")) or ((ctype == "refund_delay" or "refund" in actions) and third_claim))
    if third_claim and (ctype == "refund_delay" or "refund" in actions):
        why += " Customer has at least two other refund claims in the prior 90 days; human approval is required."
    if ("refund" in actions or ctype == "refund_delay") and value > Decimal("2000.00"):
        why += " Proposed refund value exceeds ₹2,000 and requires human approval."
    return {"actions": actions, "human": human, "reason": why}


def read_csv_rows(folder: Path, table: str) -> list[dict[str, str]]:
    with (folder / f"{table}.csv").open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def independent_test_decision(row: dict[str, str], records: dict[str, list[dict[str, str]]]) -> tuple[list[str], bool, str]:
    """Independent, CSV-backed re-derivation; deliberately does not call derive_decision."""
    orders = {int(x["id"]): x for x in records["orders"]}
    items = {int(x["id"]): x for x in records["order_items"]}
    products = {int(x["id"]): x for x in records["products"]}
    payments = {int(x["order_id"]): x for x in records["payments"]}
    refunds = records["refunds"]
    oid, cid = int(row["order_id"]), int(row["customer_id"])
    order, item = orders[oid], items[int(row["order_item_id"])]
    pay = payments[oid]
    day = date.fromisoformat(row["complaint_date"])
    delivery = dt_date(order["delivered_at"])
    promised = date.fromisoformat(order["promised_date"])
    amount = Decimal(item["unit_price"]) * int(item["quantity"])
    bad = (order["status"] == "delivered" and not order["delivered_at"]) or (pay["status"] == "failed" and order["status"] in ("shipped", "delivered"))
    prior = 0
    for rf in refunds:
        p = next(x for x in records["payments"] if int(x["id"]) == int(rf["payment_id"]))
        ro = orders[int(p["order_id"])]
        rday = dt_date(rf["requested_at"])
        if int(ro["customer_id"]) == cid and int(p["order_id"]) != oid and rday and day - timedelta(days=90) <= rday < day:
            prior += 1
    third = prior >= 2
    kind = row["expected_type"]
    if kind == "unclear":
        return [], True, "Unclear complaint; human review."
    if bad:
        return [], True, "Missing/conflicting record."
    actions: list[str] = []
    why = ""
    if kind == "delayed":
        late = ((delivery if delivery else day) - promised).days
        if 1 <= late <= 3:
            actions, why = ["apology", "priority_ticket"], "1-3 days late."
        elif late >= 4:
            actions, why = ["coupon", "priority_ticket"], "4+ days late; ₹100 coupon."
        else:
            return [], True, "Not late; outside the delayed policy."
    elif kind in ("damaged", "missing_item", "wrong_item"):
        if delivery is None:
            return [], True, "No delivery timestamp; cannot establish claim age."
        age = (day - delivery).days
        max_age = {"damaged": 7, "missing_item": 3, "wrong_item": 7}[kind]
        if age < 0 or age > max_age:
            return [], True, "Outside inclusive time window."
        if kind == "damaged":
            if row["has_photo"] != "true":
                return [], True, "Photo missing; human review."
            actions = ["refund" if int(products[int(item["product_id"])]["stock"]) == 0 else "replacement"]
            why = "Damage claim with photo; approval required."
        elif kind == "missing_item":
            actions, why = ["reship"], "Within missing-item window; human confirmation."
        else:
            actions = ["refund" if int(products[int(item["product_id"])]["stock"]) == 0 else "replacement"]
            why = "Within wrong-item window; stock determines refund or replacement."
    elif kind == "refund_delay":
        own = []
        for rf in refunds:
            p = next(x for x in records["payments"] if int(x["id"]) == int(rf["payment_id"]))
            if int(p["order_id"]) == oid:
                own.append(rf)
        if not own:
            return [], True, "Refund record missing."
        rf = max(own, key=lambda x: int(x["id"]))
        pending = (day - dt_date(rf["requested_at"])).days
        if rf["status"] != "pending" or pending <= 7:
            return [], True, "Refund not pending for more than seven days."
        actions, why = ["priority_ticket"], "Pending at least eight days; finance ticket."
    else:
        return [], True, "Unknown complaint category."
    human = kind in ("damaged", "missing_item") or (("refund" in actions or kind == "refund_delay") and amount > Decimal("2000.00")) or ((kind == "refund_delay" or "refund" in actions) and third)
    if third and (kind == "refund_delay" or "refund" in actions):
        why += " Third refund claim in 90 days."
    if ("refund" in actions or kind == "refund_delay") and amount > Decimal("2000.00"):
        why += " Refund exceeds ₹2,000."
    return actions, human, why


def self_check(folder: Path) -> None:
    records = {t: read_csv_rows(folder, t) for t in TABLE_COLUMNS}
    tests = []
    with (folder / "test_complaints.csv").open(newline="", encoding="utf-8") as f:
        tests = list(csv.DictReader(f))
    errors: list[str] = []
    expected_counts = {"customers": 500, "staff": 5, "products": 100, "orders": 2000, "payments": 2000,
                       "refunds": 200, "policy_rules": 8, "complaints": 300, "feedback": 0, "audit_log": 0}
    for table, expected in expected_counts.items():
        if len(records[table]) != expected:
            errors.append(f"{table}: expected {expected}, found {len(records[table])}")
    if not 2000 <= len(records["order_items"]) <= 6000:
        errors.append("order_items count is outside 1-3 per order")
    if len(tests) != 100:
        errors.append(f"test_complaints: expected 100, found {len(tests)}")

    customers = {int(x["id"]) for x in records["customers"]}
    products = {int(x["id"]): x for x in records["products"]}
    orders = {int(x["id"]): x for x in records["orders"]}
    items = {int(x["id"]): x for x in records["order_items"]}
    payments = {int(x["id"]): x for x in records["payments"]}
    payment_by_order = {int(x["order_id"]): x for x in records["payments"]}
    item_total: dict[int, Decimal] = defaultdict(Decimal)
    item_counts = Counter()
    for it in records["order_items"]:
        oid = int(it["order_id"]); item_counts[oid] += 1
        if oid not in orders or int(it["product_id"]) not in products:
            errors.append(f"order_item {it['id']} has broken foreign key")
        item_total[oid] += Decimal(it["unit_price"]) * int(it["quantity"])
    for oid in orders:
        if item_counts[oid] not in (1, 2, 3):
            errors.append(f"order {oid} has {item_counts[oid]} items")
    for p in records["payments"]:
        oid = int(p["order_id"])
        if oid not in orders or Decimal(p["amount"]) != item_total[oid]:
            errors.append(f"payment {p['id']} does not equal order item total")
    for o in records["orders"]:
        ordered = dt_date(o["ordered_at"]); promised = date.fromisoformat(o["promised_date"]); delivered = dt_date(o["delivered_at"])
        if int(o["customer_id"]) not in customers or promised < ordered:
            errors.append(f"order {o['id']} has invalid customer/date order")
        if delivered and delivered < ordered:
            errors.append(f"order {o['id']} delivered before it was ordered")
    payment_order_counts = Counter(int(x["order_id"]) for x in records["payments"])
    if len(payment_order_counts) != 2000 or any(v != 1 for v in payment_order_counts.values()):
        errors.append("each order must have exactly one payment")
    for p in records["payments"]:
        o = orders[int(p["order_id"])]
        paid = dt_date(p["paid_at"])
        if p["status"] == "paid" and not paid:
            errors.append(f"paid payment {p['id']} lacks paid_at")
        if paid and paid < dt_date(o["ordered_at"]):
            errors.append(f"payment {p['id']} predates order")
        if paid and o["delivered_at"] and datetime.fromisoformat(p["paid_at"]) > datetime.fromisoformat(o["delivered_at"]):
            errors.append(f"payment {p['id']} paid after delivery")
    for rf in records["refunds"]:
        p = payments[int(rf["payment_id"])]
        if Decimal(rf["amount"]) > Decimal(p["amount"]):
            errors.append(f"refund {rf['id']} exceeds payment")
        requested = datetime.fromisoformat(rf["requested_at"])
        paid = datetime.fromisoformat(p["paid_at"]) if p["paid_at"] else None
        if paid and requested < paid:
            errors.append(f"refund {rf['id']} requested before payment")
        if rf["completed_at"] and datetime.fromisoformat(rf["completed_at"]) < requested:
            errors.append(f"refund {rf['id']} completed before request")

    # FK and ownership checks for historical complaints and action rows.
    complaint_by_id = {int(x["id"]): x for x in records["complaints"]}
    if len({x["message"] for x in records["complaints"]}) < 150:
        errors.append("past complaints must contain at least 150 distinct messages")
    for c in records["complaints"]:
        oid = int(c["order_id"]); cid = int(c["customer_id"])
        if oid not in orders or orders[oid]["customer_id"] != str(cid):
            errors.append(f"complaint {c['id']} customer does not own order")
        if c["order_item_id"] and (int(c["order_item_id"]) not in items or int(items[int(c["order_item_id"])]["order_id"]) != oid):
            errors.append(f"complaint {c['id']} item does not belong to order")
        if dt_date(c["created_at"]) > REFERENCE_DATE:
            errors.append(f"complaint {c['id']} is after reference date")
        if orders[oid]["delivered_at"] and datetime.fromisoformat(c["created_at"]) < datetime.fromisoformat(orders[oid]["delivered_at"]):
            errors.append(f"complaint {c['id']} predates delivery")
        if datetime.fromisoformat(c["created_at"]) < datetime.fromisoformat(orders[oid]["ordered_at"]):
            errors.append(f"complaint {c['id']} predates order")
    live = Counter()
    for a in records["recovery_actions"]:
        cid = int(a["complaint_id"])
        if cid not in complaint_by_id:
            errors.append(f"action {a['id']} has no complaint")
        if a["policy_rule_id"] and int(a["policy_rule_id"]) not in {int(x["id"]) for x in records["policy_rules"]}:
            errors.append(f"action {a['id']} has invalid policy_rule_id")
        if a["reviewed_by"] and not (1 <= int(a["reviewed_by"]) <= 5):
            errors.append(f"action {a['id']} has invalid reviewer")
        if a["status"] in ("pending_approval", "approved", "done"):
            live[(cid, a["action_type"])] += 1
        if cid in complaint_by_id and datetime.fromisoformat(a["created_at"]) < datetime.fromisoformat(complaint_by_id[cid]["created_at"]):
            errors.append(f"action {a['id']} predates complaint")
    for key, count in live.items():
        if count > 1:
            errors.append(f"duplicate live action {key}")

    # Test-set isolation, exact case distribution, 100 unique messages, and independent labels.
    test_orders = [int(x["order_id"]) for x in tests]
    if len(set(test_orders)) != 100:
        errors.append("test cases do not each use a different order")
    if set(test_orders) & {int(c["order_id"]) for c in records["complaints"]}:
        errors.append("a test order has a past complaint")
    if len({x["message"] for x in tests}) != 100:
        errors.append("test messages are not 100 unique strings")
    expected_type_by_case = {}
    for lo, hi, label in ((1, 18, "delayed"), (19, 36, "damaged"), (37, 54, "missing_item"),
                          (55, 72, "wrong_item"), (73, 90, "refund_delay"), (91, 100, "unclear")):
        for case_id in range(lo, hi + 1):
            expected_type_by_case[case_id] = label
    for test_row in tests:
        if expected_type_by_case.get(int(test_row["case_id"])) != test_row["expected_type"]:
            errors.append(f"test case {test_row['case_id']} has incorrect expected_type label")
    expected_policy_rows = [
        ("delayed", "1", "3", "apology", "", "false", "false"),
        ("delayed", "1", "3", "priority_ticket", "", "false", "false"),
        ("delayed", "4", "", "coupon", "100.00", "false", "false"),
        ("delayed", "4", "", "priority_ticket", "", "false", "false"),
        ("damaged", "0", "7", "replacement", "", "true", "true"),
        ("missing_item", "0", "3", "reship", "", "false", "true"),
        ("wrong_item", "0", "7", "replacement", "", "false", "false"),
        ("refund_delay", "8", "", "priority_ticket", "", "false", "false"),
    ]
    actual_policy_rows = [(x["complaint_type"], x["min_days"], x["max_days"], x["action"], x["coupon_amount"], x["needs_photo"], x["needs_human"]) for x in records["policy_rules"]]
    if actual_policy_rows != expected_policy_rows:
        errors.append("policy_rules CSV does not exactly match the agreed eight rows")
    distribution = Counter(x["expected_type"] for x in tests)
    expected_distribution = {"delayed": 18, "damaged": 18, "missing_item": 18, "wrong_item": 18, "refund_delay": 18, "unclear": 10}
    if dict(distribution) != expected_distribution:
        errors.append(f"wrong test type distribution: {dict(distribution)}")
    for row in tests:
        if row["complaint_date"] != REFERENCE_DATE.isoformat():
            errors.append(f"test case {row['case_id']} has wrong complaint_date")
        oid = int(row["order_id"]); iid = int(row["order_item_id"])
        if oid not in orders or int(orders[oid]["customer_id"]) != int(row["customer_id"]):
            errors.append(f"test case {row['case_id']} ownership mismatch")
        if iid not in items or int(items[iid]["order_id"]) != oid:
            errors.append(f"test case {row['case_id']} item/order mismatch")
        actions, human, _ = independent_test_decision(row, records)
        actual_actions = [x for x in row["expected_actions"].split(";") if x]
        if actual_actions != actions or row["expected_human"] != str(human).lower():
            errors.append(f"test case {row['case_id']} expected label mismatch: stored={actual_actions}/{row['expected_human']} derived={actions}/{human}")

    # Exact scenario composition for the requested 100 test cases.
    scenarios = Counter()
    for row in tests:
        kind = row["expected_type"]; order = orders[int(row["order_id"])]
        delivery = dt_date(order["delivered_at"]); promised = date.fromisoformat(order["promised_date"])
        if kind == "delayed":
            if order["status"] == "delivered" and delivery is None: scenarios["delayed_missing_timestamp"] += 1
            elif order["status"] != "delivered": scenarios["delayed_undelivered"] += 1
            else: scenarios[f"delayed_late_{(delivery-promised).days}"] += 1
        elif kind in ("damaged", "missing_item", "wrong_item"):
            age = (REFERENCE_DATE-delivery).days if delivery else -999
            scenarios[f"{kind}_age_{age}"] += 1
            if kind == "damaged":
                scenarios["damaged_photo" if row["has_photo"] == "true" else "damaged_no_photo"] += 1
                if age <= 7:
                    scenarios["damaged_in_window_photo" if row["has_photo"] == "true" else "damaged_in_window_no_photo"] += 1
                else:
                    scenarios["damaged_outside_window"] += 1
            if kind == "wrong_item":
                item = items[int(row["order_item_id"])]
                out = int(products[int(item["product_id"])]["stock"]) == 0
                value = Decimal(item["unit_price"]) * int(item["quantity"])
                scenarios["wrong_out_of_stock" if out else "wrong_in_stock"] += 1
                if out and value <= Decimal("2000"):
                    scenarios["wrong_out_low_value"] += 1
                if out and value > Decimal("2000"):
                    scenarios["wrong_out_high_value"] += 1
        elif kind == "refund_delay":
            own = [r for r in records["refunds"] if int(payments[int(r["payment_id"])]["order_id"]) == int(row["order_id"])]
            if own:
                age = (REFERENCE_DATE-dt_date(own[0]["requested_at"])).days
                scenarios[f"refund_pending_{age}"] += 1
                item = items[int(row["order_item_id"])]
                value = Decimal(item["unit_price"]) * int(item["quantity"])
                if value > Decimal("2000"):
                    scenarios["refund_delay_high_value"] += 1
                prior_refund_count = 0
                for historical_refund in records["refunds"]:
                    hp = payments[int(historical_refund["payment_id"])]
                    ho = orders[int(hp["order_id"])]
                    hd = dt_date(historical_refund["requested_at"])
                    if int(ho["customer_id"]) == int(row["customer_id"]) and int(hp["order_id"]) != int(row["order_id"]) and hd and REFERENCE_DATE - timedelta(days=90) <= hd < REFERENCE_DATE:
                        prior_refund_count += 1
                if prior_refund_count >= 2:
                    scenarios["refund_delay_third_claim"] += 1
    required_edges = {
        "delayed_late_1": 3, "delayed_late_3": 3, "delayed_late_4": 3, "delayed_late_10": 3,
        "delayed_undelivered": 3, "delayed_missing_timestamp": 1,
        "damaged_photo": 12, "damaged_no_photo": 6,
        "missing_item_age_0": 3, "missing_item_age_3": 3,
        "wrong_out_of_stock": 7,
    }
    for key, minimum in required_edges.items():
        if scenarios[key] < minimum:
            errors.append(f"test scenario {key}: expected at least {minimum}, found {scenarios[key]}")
    if scenarios["damaged_in_window_photo"] != 6 or scenarios["damaged_in_window_no_photo"] != 6 or scenarios["damaged_outside_window"] != 6:
        errors.append("damaged test cases must be 6 eligible with photo, 6 in-window without photo, and 6 outside")
    if scenarios["wrong_out_low_value"] != 4 or scenarios["wrong_out_high_value"] != 3:
        errors.append("wrong-item out-of-stock split must be four <=₹2,000 and three >₹2,000")
    if scenarios["refund_delay_third_claim"] != 3 or scenarios["refund_delay_high_value"] != 2:
        errors.append("refund-delay set must contain three third claims and two >₹2,000 cases")
    if scenarios["delayed_late_0"] != 2:
        errors.append(f"expected exactly two not-late delayed cases, found {scenarios['delayed_late_0']}")
    if scenarios["damaged_age_8"] + sum(scenarios[f"damaged_age_{d}"] for d in range(9, 31)) != 6:
        errors.append("expected exactly six damaged cases at day 8 or later")
    if sum(scenarios[f"missing_item_age_{d}"] for d in range(4, 31)) != 6:
        errors.append("expected exactly six missing-item cases at day 4 or later")
    if sum(scenarios[f"wrong_item_age_{d}"] for d in range(8, 31)) != 5:
        errors.append("expected exactly five wrong-item cases at day 8 or later")
    if sum(scenarios[f"refund_pending_{d}"] for d in range(0, 8)) != 5:
        errors.append("expected exactly five refund-delay cases pending seven days or less")
    if sum(scenarios[f"refund_pending_{d}"] for d in range(8, 91)) != 13:
        errors.append("expected exactly thirteen refund-delay cases pending eight or more days")

    if errors:
        raise SystemExit("SELF-CHECK FAILED:\n- " + "\n- ".join(errors[:80]))

    print("SELF-CHECK: PASS")
    print("CSV row counts:")
    for table in TABLE_COLUMNS:
        print(f"  {table:18s} {len(records[table]):5d}")
    print(f"  {'test_complaints':18s} {len(tests):5d}")
    print("Test distribution:", dict(distribution))
    print("Test scenario counts:")
    for key, value in sorted(scenarios.items()):
        print(f"  {key:34s} {value}")
    print("Data-quality edge counts:")
    print("  delivered status without delivered_at:", sum(x["status"] == "delivered" and not x["delivered_at"] for x in records["orders"]))
    print("  failed payment on shipped/delivered order:", sum(x["status"] == "failed" and orders[int(x["order_id"])]["status"] in ("shipped", "delivered") for x in records["payments"]))
    print("  out-of-stock products:", sum(int(x["stock"]) == 0 for x in records["products"]))
    print("  item rows priced above ₹2,000:", sum(Decimal(x["unit_price"]) > Decimal("2000") for x in records["order_items"]))
    print("  refunds:", len(records["refunds"]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate and independently validate synthetic recovery data.")
    parser.add_argument("--output-dir", default="generated_data")
    args = parser.parse_args()
    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    data = build_dataset()
    for table in TABLE_COLUMNS:
        write_csv(output / f"{table}.csv", TABLE_COLUMNS[table], data[table])
    write_csv(output / "test_complaints.csv", TEST_COLUMNS, data["test_complaints"])
    (output / "load.sql").write_text(make_load_sql(), encoding="utf-8")
    self_check(output)
    print(f"\nGenerated all files in: {output.resolve()}")


if __name__ == "__main__":
    main()
