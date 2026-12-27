-- Phase 1 migration 001: link refunds to recovery_actions (at most one refund per action).
-- Safe and idempotent for existing databases:
--   - Existing refund rows remain untouched with recovery_action_id = NULL.
--   - PostgreSQL UNIQUE allows multiple NULLs while enforcing uniqueness on non-NULL IDs.

ALTER TABLE public.refunds
  ADD COLUMN IF NOT EXISTS recovery_action_id INT;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'refunds_recovery_action_id_fkey'
      AND conrelid = 'public.refunds'::regclass
  ) THEN
    ALTER TABLE public.refunds
      ADD CONSTRAINT refunds_recovery_action_id_fkey
      FOREIGN KEY (recovery_action_id) REFERENCES public.recovery_actions(id);
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'refunds_recovery_action_id_key'
      AND conrelid = 'public.refunds'::regclass
  ) THEN
    ALTER TABLE public.refunds
      ADD CONSTRAINT refunds_recovery_action_id_key
      UNIQUE (recovery_action_id);
  END IF;
END
$$;
