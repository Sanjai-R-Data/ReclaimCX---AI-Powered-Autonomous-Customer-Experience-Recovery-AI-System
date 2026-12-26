-- Run from this directory after applying schema.sql.
-- Empty CSV fields are loaded as SQL NULL.
BEGIN;
\copy customers (id, name, email, password_hash) FROM 'customers.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy staff (id, name, email, password_hash) FROM 'staff.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy products (id, name, price, stock) FROM 'products.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy orders (id, customer_id, status, ordered_at, promised_date, delivered_at) FROM 'orders.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy order_items (id, order_id, product_id, quantity, unit_price) FROM 'order_items.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy payments (id, order_id, amount, status, paid_at) FROM 'payments.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy refunds (id, payment_id, amount, status, requested_at, completed_at) FROM 'refunds.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy policy_rules (id, complaint_type, min_days, max_days, action, coupon_amount, needs_photo, needs_human) FROM 'policy_rules.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy complaints (id, customer_id, order_id, order_item_id, message, photo_path, complaint_type, sentiment, urgency, status, created_at) FROM 'complaints.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy recovery_actions (id, complaint_id, policy_rule_id, action_type, amount, reason, status, reviewed_by, created_at) FROM 'recovery_actions.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy feedback (id, complaint_id, resolved, rating, comment, created_at) FROM 'feedback.csv' WITH (FORMAT csv, HEADER true, NULL '')
\copy audit_log (id, complaint_id, step, details, created_at) FROM 'audit_log.csv' WITH (FORMAT csv, HEADER true, NULL '')

SELECT setval(pg_get_serial_sequence('customers', 'id'), COALESCE((SELECT MAX(id) FROM customers), 1), EXISTS (SELECT 1 FROM customers));
SELECT setval(pg_get_serial_sequence('staff', 'id'), COALESCE((SELECT MAX(id) FROM staff), 1), EXISTS (SELECT 1 FROM staff));
SELECT setval(pg_get_serial_sequence('products', 'id'), COALESCE((SELECT MAX(id) FROM products), 1), EXISTS (SELECT 1 FROM products));
SELECT setval(pg_get_serial_sequence('orders', 'id'), COALESCE((SELECT MAX(id) FROM orders), 1), EXISTS (SELECT 1 FROM orders));
SELECT setval(pg_get_serial_sequence('order_items', 'id'), COALESCE((SELECT MAX(id) FROM order_items), 1), EXISTS (SELECT 1 FROM order_items));
SELECT setval(pg_get_serial_sequence('payments', 'id'), COALESCE((SELECT MAX(id) FROM payments), 1), EXISTS (SELECT 1 FROM payments));
SELECT setval(pg_get_serial_sequence('refunds', 'id'), COALESCE((SELECT MAX(id) FROM refunds), 1), EXISTS (SELECT 1 FROM refunds));
SELECT setval(pg_get_serial_sequence('policy_rules', 'id'), COALESCE((SELECT MAX(id) FROM policy_rules), 1), EXISTS (SELECT 1 FROM policy_rules));
SELECT setval(pg_get_serial_sequence('complaints', 'id'), COALESCE((SELECT MAX(id) FROM complaints), 1), EXISTS (SELECT 1 FROM complaints));
SELECT setval(pg_get_serial_sequence('recovery_actions', 'id'), COALESCE((SELECT MAX(id) FROM recovery_actions), 1), EXISTS (SELECT 1 FROM recovery_actions));
SELECT setval(pg_get_serial_sequence('feedback', 'id'), COALESCE((SELECT MAX(id) FROM feedback), 1), EXISTS (SELECT 1 FROM feedback));
SELECT setval(pg_get_serial_sequence('audit_log', 'id'), COALESCE((SELECT MAX(id) FROM audit_log), 1), EXISTS (SELECT 1 FROM audit_log));
COMMIT;
