BEGIN IMMEDIATE;

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key TEXT NOT NULL UNIQUE,
  spec TEXT NOT NULL CHECK (json_valid(spec)),
  submitted_ms INTEGER NOT NULL,
  due_ms INTEGER NOT NULL,
  queue_deadline_ms INTEGER,
  held_at_ms INTEGER,
  state TEXT NOT NULL CHECK (state IN ('QUEUED','ACTIVE','FINALIZING','SUCCEEDED','FAILED','CANCELLED')),
  desired TEXT NOT NULL DEFAULT 'RUN' CHECK (desired IN ('RUN','HOLD','CANCEL')),
  reason TEXT NOT NULL DEFAULT 'SUBMITTED',
  intervention INTEGER NOT NULL DEFAULT 0,
  incident INTEGER NOT NULL DEFAULT 0,
  ended_ms INTEGER
) STRICT;

CREATE INDEX expiry ON jobs(queue_deadline_ms) WHERE state='QUEUED' AND desired='RUN';
CREATE INDEX runnable ON jobs(due_ms,id) WHERE state='QUEUED' AND desired='RUN';

-- One serial create operation per request, from durable dispatch through release.
CREATE TABLE acquisitions (
  id TEXT PRIMARY KEY,
  job INTEGER NOT NULL REFERENCES jobs(id),
  offering TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('DISPATCHED','UNKNOWN','ALLOCATED','RELEASING','CLOSED')),
  handle TEXT UNIQUE,
  usd INTEGER NOT NULL CHECK (usd>=0),
  cu INTEGER NOT NULL CHECK (cu>=0),
  usd_rate INTEGER NOT NULL,
  cu_rate INTEGER NOT NULL,
  UNIQUE(id,job)
) STRICT;
CREATE INDEX acquisitions_by_job ON acquisitions(job);
CREATE UNIQUE INDEX one_open_acquisition ON acquisitions(job) WHERE status!='CLOSED';

CREATE TABLE attempts (
  id TEXT PRIMARY KEY,
  job INTEGER NOT NULL REFERENCES jobs(id),
  acquisition TEXT NOT NULL UNIQUE REFERENCES acquisitions(id),
  state TEXT NOT NULL CHECK (state IN ('PREPARING','RUNNING','UNKNOWN','FINALIZING','FINISHED')),
  result TEXT,
  collection_failures INTEGER NOT NULL DEFAULT 0,
  artifacts TEXT,
  FOREIGN KEY (acquisition,job) REFERENCES acquisitions(id,job)
) STRICT;
CREATE UNIQUE INDEX one_active_attempt ON attempts(job) WHERE state!='FINISHED';

CREATE TABLE usage (
  acquisition TEXT PRIMARY KEY REFERENCES acquisitions(id),
  usd INTEGER NOT NULL CHECK (usd>=0),
  cu INTEGER NOT NULL CHECK (cu>=0)
) STRICT;
CREATE TABLE cooldown (
  offering TEXT PRIMARY KEY, until_ms INTEGER NOT NULL, failures INTEGER NOT NULL
) STRICT;

CREATE TABLE events (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT,
  job INTEGER NOT NULL REFERENCES jobs(id),
  at_ms INTEGER NOT NULL,
  event TEXT NOT NULL
) STRICT;
CREATE INDEX job_events ON events(job,sequence);
CREATE TABLE journal (
  sequence INTEGER PRIMARY KEY REFERENCES events(sequence),
  detail TEXT NOT NULL
) STRICT;
CREATE TABLE daemon (dirty INTEGER NOT NULL) STRICT;
INSERT INTO daemon VALUES(0);
PRAGMA user_version=1;
COMMIT;
