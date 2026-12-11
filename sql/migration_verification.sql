-- 分块续核迁移：在已部署的原始账上增加可恢复核验进度表
CREATE TABLE IF NOT EXISTS verification_runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  epoch integer NOT NULL,
  water bigint NOT NULL,
  status text NOT NULL CHECK (status IN ('running','different','passed')),
  last_area text,
  last_minute bigint,
  checked_buckets bigint NOT NULL DEFAULT 0,
  total_buckets bigint,
  source_receipts text,
  rollup_receipts text,
  source_buckets text,
  rollup_buckets text,
  certificate_id bigint REFERENCES certificates(id),
  mismatch jsonb,
  made_at timestamptz DEFAULT now(),
  updated_at timestamptz DEFAULT now(),
  CHECK ((status = 'running') = (certificate_id IS NULL)),
  CHECK (last_area IS NOT NULL OR checked_buckets = 0)
);
CREATE INDEX IF NOT EXISTS verification_runs_status ON verification_runs (status, id);
-- 允许在首个分块即发现差异（checked_buckets 仍为 0 时状态可为 different）
DO $$
DECLARE
  c record;
BEGIN
  -- 删除早期版本里匿名生成的两条行级检查约束（名称可能是 verification_runs_check / _check1 / _check2）
  FOR c IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'verification_runs'::regclass AND contype = 'c'
      AND conname IN ('verification_runs_check', 'verification_runs_check1', 'verification_runs_check2')
  LOOP
    EXECUTE format('ALTER TABLE verification_runs DROP CONSTRAINT %I', c.conname);
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'verification_runs_running_check') THEN
    ALTER TABLE verification_runs ADD CONSTRAINT verification_runs_running_check
      CHECK (status <> 'running' OR last_area IS NOT NULL OR checked_buckets = 0);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'verification_runs_passed_check') THEN
    ALTER TABLE verification_runs ADD CONSTRAINT verification_runs_passed_check
      CHECK (status <> 'passed' OR checked_buckets = total_buckets);
  END IF;
END $$;
