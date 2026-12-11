CREATE TABLE applied_cursor (singleton bool PRIMARY KEY DEFAULT true CHECK (singleton),
  water bigint NOT NULL, redis_id text NOT NULL, duplicates bigint NOT NULL);
INSERT INTO applied_cursor VALUES (true, 0, '0-0', 0);
CREATE TABLE application (seq bigint PRIMARY KEY, token text UNIQUE NOT NULL, digest text NOT NULL);
CREATE TABLE bucket_step (
  area text NOT NULL, minute bigint NOT NULL, seq bigint NOT NULL REFERENCES application(seq),
  n bigint NOT NULL CHECK(n >= 0), total bigint NOT NULL,
  PRIMARY KEY(area, minute, seq), CHECK(n > 0 OR total = 0)
);
CREATE INDEX bucket_prefix ON bucket_step (seq);
CREATE TABLE member_step (
  area text NOT NULL, minute bigint NOT NULL, sample text NOT NULL,
  seq bigint NOT NULL REFERENCES application(seq),
  rev integer NOT NULL, units integer,
  PRIMARY KEY(area, minute, sample, seq)
);
