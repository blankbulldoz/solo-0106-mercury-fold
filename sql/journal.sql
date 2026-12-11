CREATE TABLE write_clock (singleton bool PRIMARY KEY DEFAULT true CHECK (singleton), water bigint NOT NULL, digest text NOT NULL);
INSERT INTO write_clock VALUES (true, 0, repeat('0',64));
CREATE TABLE revisions (
  seq bigint PRIMARY KEY, token text UNIQUE NOT NULL, sample text NOT NULL,
  rev integer NOT NULL, area text NOT NULL, second bigint NOT NULL,
  units integer, body jsonb NOT NULL, previous jsonb, digest text NOT NULL,
  UNIQUE(sample, rev)
);
CREATE INDEX sample_versions ON revisions (sample, seq DESC);
CREATE TABLE emitted (singleton bool PRIMARY KEY DEFAULT true CHECK (singleton), water bigint NOT NULL);
INSERT INTO emitted VALUES (true, 0);
CREATE TABLE settings (
  singleton bool PRIMARY KEY DEFAULT true CHECK (singleton),
  lane text NOT NULL CHECK (lane IN ('journal','rollup')),
  epoch integer NOT NULL, edition integer NOT NULL, query_delay_ms integer NOT NULL,
  hold boolean NOT NULL, max_lag integer NOT NULL
);
INSERT INTO settings VALUES (true, 'journal', 1, 1, 0, false, 8);
CREATE TABLE certificates (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, epoch integer NOT NULL,
  water bigint NOT NULL, passed boolean NOT NULL, details jsonb NOT NULL,
  made_at timestamptz DEFAULT now()
);
CREATE TABLE operators (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, kind text NOT NULL,
  details jsonb NOT NULL, made_at timestamptz DEFAULT now()
);
-- 分块续核：一次核验绑定一个冻结水位，进度可在接班或热重载后继续
CREATE TABLE verification_runs (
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
  CONSTRAINT verification_runs_running_check
    CHECK (status <> 'running' OR last_area IS NOT NULL OR checked_buckets = 0),
  CONSTRAINT verification_runs_passed_check
    CHECK (status <> 'passed' OR checked_buckets = total_buckets)
);
CREATE INDEX verification_runs_status ON verification_runs (status, id);
