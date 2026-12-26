-- Customer Experience Recovery: PostgreSQL schema (draft 1)

CREATE TABLE customers (
  id            SERIAL PRIMARY KEY,
  name          TEXT NOT NULL,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL
);

CREATE TABLE staff (
  id            SERIAL PRIMARY KEY,
  name          TEXT NOT NULL,
  email         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL
);

CREATE TABLE products (
  id    SERIAL PRIMARY KEY,
  name  TEXT NOT NULL,
  price NUMERIC(10,2) NOT NULL CHECK (price >= 0),
  stock INT NOT NULL DEFAULT 0 CHECK (stock >= 0)
);

CREATE TABLE orders (
  id            SERIAL PRIMARY KEY,
  customer_id   INT NOT NULL REFERENCES customers(id),
  status        TEXT NOT NULL CHECK (status IN ('placed','shipped','delivered','cancelled')),
  ordered_at    TIMESTAMPTZ NOT NULL,
  promised_date DATE NOT NULL,
  delivered_at  TIMESTAMPTZ,
  UNIQUE (id, customer_id)
);

CREATE TABLE order_items (
  id         SERIAL PRIMARY KEY,
  order_id   INT NOT NULL REFERENCES orders(id),
  product_id INT NOT NULL REFERENCES products(id),
  quantity   INT NOT NULL CHECK (quantity > 0),
  unit_price NUMERIC(10,2) NOT NULL CHECK (unit_price >= 0),
  UNIQUE (id, order_id)
);

CREATE TABLE payments (
  id       SERIAL PRIMARY KEY,
  order_id INT NOT NULL REFERENCES orders(id),
  amount   NUMERIC(10,2) NOT NULL CHECK (amount > 0),
  status   TEXT NOT NULL CHECK (status IN ('paid','failed')),
  paid_at  TIMESTAMPTZ
);

CREATE TABLE refunds (
  id           SERIAL PRIMARY KEY,
  payment_id   INT NOT NULL REFERENCES payments(id),
  amount       NUMERIC(10,2) NOT NULL CHECK (amount > 0),
  status       TEXT NOT NULL CHECK (status IN ('pending','completed','failed')),
  requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at TIMESTAMPTZ
);

CREATE TABLE policy_rules (
  id              SERIAL PRIMARY KEY,
  complaint_type  TEXT NOT NULL CHECK (complaint_type IN
                    ('delayed','damaged','missing_item','wrong_item','refund_delay')),
  min_days        INT,
  max_days        INT,
  action          TEXT NOT NULL,
  coupon_amount   NUMERIC(10,2),
  needs_photo     BOOLEAN NOT NULL DEFAULT FALSE,
  needs_human     BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE complaints (
  id             SERIAL PRIMARY KEY,
  customer_id    INT NOT NULL REFERENCES customers(id),
  order_id       INT NOT NULL,
  order_item_id  INT,
  message        TEXT NOT NULL,
  photo_path     TEXT,
  complaint_type TEXT CHECK (complaint_type IN
                   ('delayed','damaged','missing_item','wrong_item','refund_delay','unclear')),
  sentiment      TEXT CHECK (sentiment IN ('positive','neutral','negative')),
  urgency        TEXT CHECK (urgency IN ('low','medium','high')),
  status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN
                   ('open','awaiting_human','awaiting_customer','resolved','reopened')),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  -- a customer can only complain about their own order and its items
  FOREIGN KEY (order_id, customer_id) REFERENCES orders(id, customer_id),
  FOREIGN KEY (order_item_id, order_id) REFERENCES order_items(id, order_id)
);

CREATE TABLE recovery_actions (
  id             SERIAL PRIMARY KEY,
  complaint_id   INT NOT NULL REFERENCES complaints(id),
  policy_rule_id INT REFERENCES policy_rules(id),
  action_type    TEXT NOT NULL CHECK (action_type IN
                   ('apology','priority_ticket','coupon','refund','replacement','reship')),
  amount         NUMERIC(10,2),
  reason         TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN
                   ('pending_approval','approved','rejected','done','failed')),
  reviewed_by    INT REFERENCES staff(id),
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- blocks the same action running twice for one complaint
CREATE UNIQUE INDEX one_live_action ON recovery_actions (complaint_id, action_type)
  WHERE status IN ('pending_approval','approved','done');

CREATE TABLE feedback (
  id           SERIAL PRIMARY KEY,
  complaint_id INT NOT NULL REFERENCES complaints(id),
  resolved     BOOLEAN NOT NULL,
  rating       INT CHECK (rating BETWEEN 1 AND 5),
  comment      TEXT,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
  id           SERIAL PRIMARY KEY,
  complaint_id INT NOT NULL REFERENCES complaints(id),
  step         TEXT NOT NULL,
  details      JSONB NOT NULL DEFAULT '{}',
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
