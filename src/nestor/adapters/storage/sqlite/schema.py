"""Schema migrations, applied in order; the database's `user_version` is the number applied.

Never edit a released migration: append a new one.
"""

EVENTS = """
CREATE TABLE events (
    position INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL,
    version INTEGER NOT NULL,
    at TEXT NOT NULL,  -- UTC, fixed width: text order is time order
    source TEXT NOT NULL,
    session TEXT,
    payload TEXT NOT NULL  -- JSON
) STRICT;
CREATE INDEX events_by_type ON events (type, position);
CREATE INDEX events_by_session ON events (session, position);
CREATE INDEX events_by_session_type ON events (session, type, position);
CREATE INDEX events_by_time ON events (at);
CREATE TRIGGER events_are_never_updated BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;
CREATE TRIGGER events_are_never_deleted BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END;
"""

MEMORIES = """
CREATE TABLE memories (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    place TEXT NOT NULL,  -- people/<id>, home, household, projects/<name>, topics/<name>
    label TEXT NOT NULL,  -- the words of its project's or topic's name, searched with its text
    source TEXT,
    told_by TEXT,
    tied_to TEXT,  -- <kind>:<id>: retired when that ends
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;
CREATE INDEX memories_by_update ON memories (updated_at);
CREATE INDEX memories_by_place ON memories (place);
CREATE INDEX memories_by_tie ON memories (tied_to) WHERE tied_to IS NOT NULL;
-- Accent-insensitive full-text index kept in step with the table.
CREATE VIRTUAL TABLE memories_text USING fts5 (
    text, label, content = 'memories', content_rowid = 'rowid', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER memories_indexed AFTER INSERT ON memories
BEGIN INSERT INTO memories_text (rowid, text, label) VALUES (new.rowid, new.text, new.label); END;
CREATE TRIGGER memories_unindexed AFTER DELETE ON memories
BEGIN
    INSERT INTO memories_text (memories_text, rowid, text, label) VALUES ('delete', old.rowid, old.text, old.label);
END;
CREATE TRIGGER memories_reindexed AFTER UPDATE ON memories
BEGIN
    INSERT INTO memories_text (memories_text, rowid, text, label) VALUES ('delete', old.rowid, old.text, old.label);
    INSERT INTO memories_text (rowid, text, label) VALUES (new.rowid, new.text, new.label);
END;
"""

EPISODES = """
CREATE TABLE episodes (
    id TEXT PRIMARY KEY,  -- the conversation's
    address TEXT NOT NULL,
    medium TEXT NOT NULL,
    participants TEXT NOT NULL,  -- JSON array of person ids: only they see it again
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    summary TEXT NOT NULL,
    topics TEXT NOT NULL  -- JSON array
) STRICT;
CREATE INDEX episodes_by_end ON episodes (ended_at);
CREATE VIRTUAL TABLE episodes_text USING fts5 (
    summary, topics, content = 'episodes', content_rowid = 'rowid', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER episodes_indexed AFTER INSERT ON episodes
BEGIN INSERT INTO episodes_text (rowid, summary, topics) VALUES (new.rowid, new.summary, new.topics); END;
CREATE TRIGGER episodes_unindexed AFTER DELETE ON episodes
BEGIN
    INSERT INTO episodes_text (episodes_text, rowid, summary, topics)
    VALUES ('delete', old.rowid, old.summary, old.topics);
END;
CREATE TRIGGER episodes_reindexed AFTER UPDATE ON episodes
BEGIN
    INSERT INTO episodes_text (episodes_text, rowid, summary, topics)
    VALUES ('delete', old.rowid, old.summary, old.topics);
    INSERT INTO episodes_text (rowid, summary, topics) VALUES (new.rowid, new.summary, new.topics);
END;
"""

SECRETS = """
CREATE TABLE secrets (
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    sealed BLOB NOT NULL,  -- nonce + AES-GCM ciphertext of the JSON object, bound to (owner, name)
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner, name)
) STRICT;
"""

VERIFIERS = """
CREATE TABLE verifiers (
    owner TEXT PRIMARY KEY,  -- account:<id>, invitation:<id>
    verifier TEXT NOT NULL,  -- a scrypt hash or a SHA-256 digest, never the secret itself
    updated_at TEXT NOT NULL
) STRICT;
"""

ACTIVITY = """
CREATE TABLE account_activity (
    account_id TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL  -- UTC, fixed width: the last sign-in or authenticated request
) STRICT;
"""

READ_MARKS = """
CREATE TABLE read_marks (
    account_id TEXT PRIMARY KEY,
    position INTEGER NOT NULL  -- the journal position the account's thread on the web was read up to
) STRICT;
"""

PUSH = """
CREATE TABLE push_subscriptions (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    endpoint TEXT NOT NULL UNIQUE,  -- where the device's push service takes its notifications: one row per device
    p256dh TEXT NOT NULL,  -- the device's public key and secret, base64url: what notifications are encrypted for
    auth TEXT NOT NULL,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_success_at TEXT
) STRICT;
CREATE INDEX push_subscriptions_by_account ON push_subscriptions (account_id, created_at);
"""

VOICES = """
CREATE TABLE voices (
    person TEXT PRIMARY KEY,
    space TEXT NOT NULL,  -- the voice model's space: voiceprints of another one are never compared
    learning INTEGER NOT NULL,  -- whether everyday turns may still add to it
    enrolled_at TEXT NOT NULL
) STRICT;
CREATE TABLE voiceprints (
    person TEXT NOT NULL REFERENCES voices (person) ON DELETE CASCADE,
    anchor INTEGER NOT NULL,  -- 1: from the recording the person agreed to; 0: learned since
    vector BLOB NOT NULL,  -- unit length, float64
    turn TEXT,  -- the turn a learned one comes from
    room TEXT,
    at TEXT NOT NULL
) STRICT;
CREATE INDEX voiceprints_by_person ON voiceprints (person, anchor, at);
CREATE INDEX voiceprints_by_turn ON voiceprints (turn);
"""

USAGE = """
CREATE TABLE usage (
    id TEXT PRIMARY KEY,  -- the `usage.recorded` event's: a projection of the journal, rebuilt from it at will
    position INTEGER NOT NULL,  -- in the journal
    at TEXT NOT NULL,  -- UTC, fixed width
    hour TEXT NOT NULL,  -- the buckets it falls in, in the household's time zone (`usage_zone`)
    day TEXT NOT NULL,
    week TEXT NOT NULL,  -- its Monday
    month TEXT NOT NULL,
    consumer TEXT NOT NULL,
    kind TEXT NOT NULL,
    provider TEXT NOT NULL,
    served TEXT,
    input_tokens REAL NOT NULL,  -- one column per `Unit`, 0 when the call did not consume it
    cached_input_tokens REAL NOT NULL,
    cache_write_tokens REAL NOT NULL,
    output_tokens REAL NOT NULL,
    images REAL NOT NULL,
    audio_seconds REAL NOT NULL,
    characters REAL NOT NULL,
    requests REAL NOT NULL,
    cost_nusd INTEGER,  -- null: unknown
    basis TEXT NOT NULL,
    price TEXT,
    duration_ms INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    purpose TEXT NOT NULL,
    person TEXT,
    channel TEXT,
    medium TEXT,
    session TEXT,
    conversation TEXT,
    turn TEXT,
    origin TEXT,
    prompt_stable INTEGER,  -- what the request was made of, in characters, when its caller said (`PromptShape`)
    prompt_household INTEGER,
    prompt_turn INTEGER,
    prompt_tools INTEGER,  -- how many tools were offered
    prompt_tool_chars INTEGER
) STRICT;
CREATE INDEX usage_by_time ON usage (at);
CREATE INDEX usage_by_position ON usage (position);
CREATE TABLE usage_zone (
    timezone TEXT NOT NULL  -- the zone the buckets are in: one row
) STRICT;
"""

MIGRATIONS: tuple[str, ...] = (
    EVENTS + MEMORIES + EPISODES + SECRETS + VERIFIERS + ACTIVITY + READ_MARKS + PUSH + VOICES + USAGE,
)
