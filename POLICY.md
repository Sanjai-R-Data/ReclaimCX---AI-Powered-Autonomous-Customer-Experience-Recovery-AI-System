# Recovery policy

All day counts are calendar days, and limits include the number shown. "Today" during evaluation is 2026-12-01.

## Rules by complaint type

| Complaint | Condition | Action | Human approval |
|---|---|---|---|
| delayed | 1 to 3 days late | apology, priority_ticket | No |
| delayed | 4 or more days late | ₹100 coupon, priority_ticket | No |
| damaged | 0 to 7 days since delivery, with photo | replacement (refund if out of stock) | Yes |
| missing_item | 0 to 3 days since delivery | reship | Yes |
| wrong_item | 0 to 7 days since delivery | replacement (refund if out of stock) | No, unless a rule below applies |
| refund_delay | refund pending 8 or more days | priority_ticket | No, unless a rule below applies |

Days late = delivery date (or complaint date, if not yet delivered) minus promised date.

## Rules that need human approval

- A refund amount (quantity × unit price) above ₹2,000.
- A third refund claim: the customer has 2 or more **other** refunds requested in the 90 days before the complaint. This applies to refund_delay complaints and refund actions.

When approval is needed, the system proposes the action and waits.

## Cases with no action (send to a human)

- Outside every rule: not late, time limit passed, no photo for damage, or refund pending 7 days or less.
- Unclear complaint.
- Missing or conflicting records: status "delivered" with no delivery date, or a failed payment on a shipped or delivered order.

A shipped order that has no delivery date yet is **not** a conflict.

### Staff-only failed-payment exception

Automatic refunds are always blocked whenever an order has a failed payment record.

A staff member may approve a refund despite historical failed payment attempts only when all of the following hold:
1. The order has exactly one `paid` payment record (no `paid` payment or multiple `paid` payments remains blocked).
2. The staff member explicitly acknowledges every specific failed payment record ID on the order.
3. The staff member supplies a mandatory non-empty reason.
4. All other refund rules pass (positive finite amount, within the paid amount, cumulative pending and completed refunds not exceeding the paid amount, and idempotency).

At execution time, the exact current failed payment IDs are revalidated under lock. If any new failed payment appeared or any acknowledged failed payment changed, execution is rejected and fresh staff acknowledgement is required. There is never an automatic bypass.

Never reject a complaint automatically.
