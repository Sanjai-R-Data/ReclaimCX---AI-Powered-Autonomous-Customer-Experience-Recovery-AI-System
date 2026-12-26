UPDATE complaints c SET status = CASE
  WHEN NOT EXISTS (SELECT 1 FROM recovery_actions a WHERE a.complaint_id = c.id)
    OR EXISTS (SELECT 1 FROM recovery_actions a WHERE a.complaint_id = c.id AND a.status = 'pending_approval')
  THEN 'awaiting_human' ELSE 'awaiting_customer' END;
