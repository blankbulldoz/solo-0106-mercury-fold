CREATE TABLE write_clock (singleton bool PRIMARY KEY DEFAULT true CHECK (singleton), water bigint NOT NULL, digest text NOT NULL);
INSERT INTO write_clock VALUES (true, 0, repeat('0',64));
CREATE TABLE revisions (
  seq bigint PRIMARY KEY, token text UNIQUE NOT NULL, sample text NOT NULL,
  rev integer NOT NULL, area text NOT NULL, second bigint NOT NULL,
  units integer, body jsonb NOT NULL, previous jsonb, digest text NOT NULL,
  UNIQUE(sample, rev)
);
CREATE INDEX sample_versions ON revisions (sample, seq DESC);
-- 合并重复采样：一条合并占一个全局接收号，与修订共用水位与回执链
CREATE TABLE merges (
  seq bigint PRIMARY KEY, token text UNIQUE NOT NULL,
  primary_sample text NOT NULL, secondary_sample text NOT NULL,
  primary_rev integer NOT NULL, secondary_rev integer NOT NULL,
  area text NOT NULL, second bigint NOT NULL, units integer,
  body jsonb NOT NULL, previous jsonb, digest text NOT NULL
);
CREATE INDEX merge_primary ON merges (primary_sample, seq DESC);
CREATE INDEX merge_secondary ON merges (secondary_sample, seq DESC);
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
