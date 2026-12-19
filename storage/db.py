import sqlite3
from contextlib import contextmanager


V1 = """
CREATE TABLE kv_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE account_bindings(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 account_id TEXT NOT NULL,workspace_id TEXT NOT NULL,room_id TEXT NOT NULL,dot_id TEXT NOT NULL);
CREATE TABLE channel_bindings(id INTEGER PRIMARY KEY,account_id TEXT NOT NULL,room_id TEXT NOT NULL,
 platform_id TEXT NOT NULL,sender_id TEXT NOT NULL,target TEXT NOT NULL,generation INTEGER NOT NULL,
 state TEXT NOT NULL,UNIQUE(platform_id,sender_id,generation));
CREATE TABLE channel_cursors(binding_id INTEGER PRIMARY KEY REFERENCES channel_bindings(id),message_id TEXT);
CREATE TABLE room_messages(account_id TEXT,room_id TEXT,message_id TEXT,sender_id TEXT NOT NULL,
 request_id TEXT,body TEXT,status TEXT,created INTEGER DEFAULT(unixepoch()),PRIMARY KEY(account_id,room_id,message_id));
CREATE TABLE request_mappings(account_id TEXT,room_id TEXT,request_id TEXT,platform_id TEXT,target TEXT,
 source_id TEXT,message_id TEXT,state TEXT NOT NULL,PRIMARY KEY(account_id,room_id,request_id),
 UNIQUE(platform_id,target,source_id));
CREATE TABLE outbound_queue(id INTEGER PRIMARY KEY,account_id TEXT,room_id TEXT,message_id TEXT,
 binding_id INTEGER,generation INTEGER,segment INTEGER,state TEXT NOT NULL,
 UNIQUE(account_id,room_id,message_id,binding_id,generation,segment));
CREATE TABLE inbox_items(id INTEGER PRIMARY KEY,outbound_id INTEGER REFERENCES outbound_queue(id),
 state TEXT NOT NULL,expires INTEGER);
CREATE TABLE attachments(id INTEGER PRIMARY KEY,account_id TEXT,room_id TEXT,message_id TEXT,
 file_id TEXT,mime TEXT,size INTEGER,expires INTEGER);
CREATE TABLE interactions(id INTEGER PRIMARY KEY,account_id TEXT,room_id TEXT,message_id TEXT,
 binding_id INTEGER,generation INTEGER,fingerprint TEXT,state TEXT NOT NULL,expires INTEGER);
CREATE TABLE pairing_challenges(id INTEGER PRIMARY KEY,platform_id TEXT,digest TEXT,expires INTEGER,state TEXT);
CREATE TABLE diagnostic_events(id INTEGER PRIMARY KEY,created INTEGER DEFAULT(unixepoch()),code TEXT NOT NULL);
"""


V2 = """
ALTER TABLE channel_bindings ADD COLUMN bot_account TEXT;
ALTER TABLE channel_bindings ADD COLUMN reason TEXT;
ALTER TABLE pairing_challenges ADD COLUMN account_id TEXT;
ALTER TABLE pairing_challenges ADD COLUMN room_id TEXT;
ALTER TABLE pairing_challenges ADD COLUMN bot_account TEXT;
ALTER TABLE pairing_challenges ADD COLUMN sender_id TEXT;
ALTER TABLE pairing_challenges ADD COLUMN target TEXT;
ALTER TABLE pairing_challenges ADD COLUMN review TEXT;
ALTER TABLE request_mappings ADD COLUMN binding_id INTEGER;
ALTER TABLE request_mappings RENAME COLUMN target TO sender_id;
ALTER TABLE room_messages ADD COLUMN kind TEXT;
ALTER TABLE outbound_queue ADD COLUMN body TEXT;
ALTER TABLE outbound_queue ADD COLUMN created INTEGER;
ALTER TABLE outbound_queue ADD COLUMN expires INTEGER;
CREATE UNIQUE INDEX one_inbox ON inbox_items(outbound_id);
CREATE INDEX queued ON outbound_queue(binding_id,generation,state,id);
CREATE TABLE attachment_waits(binding_id INTEGER PRIMARY KEY,generation INTEGER,expires INTEGER);
UPDATE channel_bindings SET state='retired';
UPDATE pairing_challenges SET state='cancelled';
"""


V3 = """
ALTER TABLE channel_bindings ADD COLUMN adapter TEXT NOT NULL DEFAULT 'weixin_oc';
ALTER TABLE channel_bindings ADD COLUMN mode TEXT NOT NULL DEFAULT 'direct';
ALTER TABLE channel_bindings ADD COLUMN prefixes TEXT NOT NULL DEFAULT '["*dot","*zar"]';
ALTER TABLE channel_bindings ADD COLUMN sync_mode TEXT NOT NULL DEFAULT 'inherit';
ALTER TABLE channel_bindings ADD COLUMN label_self INTEGER NOT NULL DEFAULT 1;
ALTER TABLE channel_bindings ADD COLUMN catchup_hours INTEGER NOT NULL DEFAULT 24;
ALTER TABLE channel_bindings ADD COLUMN catchup_count INTEGER NOT NULL DEFAULT 20;
ALTER TABLE channel_bindings ADD COLUMN retention_days INTEGER NOT NULL DEFAULT 7;
ALTER TABLE pairing_challenges ADD COLUMN adapter TEXT;
DELETE FROM pairing_challenges;
ALTER TABLE outbound_queue ADD COLUMN is_self INTEGER NOT NULL DEFAULT 0;
ALTER TABLE outbound_queue ADD COLUMN media TEXT;
ALTER TABLE room_messages ADD COLUMN disposition TEXT;
CREATE INDEX request_by_message ON request_mappings(account_id,room_id,message_id);
CREATE TABLE source_reviews(account_id TEXT,room_id TEXT,message_id TEXT,request_id TEXT,
 state TEXT NOT NULL,verification TEXT,PRIMARY KEY(account_id,room_id,message_id));
"""


V4 = """
ALTER TABLE interactions ADD COLUMN code TEXT;
ALTER TABLE interactions ADD COLUMN request_key TEXT;
ALTER TABLE interactions ADD COLUMN signature TEXT;
ALTER TABLE interactions ADD COLUMN kind TEXT;
ALTER TABLE interactions ADD COLUMN decision_id TEXT;
ALTER TABLE interactions ADD COLUMN remote_state TEXT;
ALTER TABLE interactions ADD COLUMN actor_key TEXT;
CREATE UNIQUE INDEX interaction_code ON interactions(code);
CREATE UNIQUE INDEX interaction_owner ON interactions(account_id,room_id,request_key,binding_id,generation);
CREATE INDEX interaction_message ON interactions(account_id,room_id,message_id,state);
UPDATE interactions SET state='expired' WHERE state='open';
"""


class Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None)
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            with self.transaction() as db:
                db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY)")
                versions = db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
                migrations = (V1, V2, V3, V4)
                if versions != [(i,) for i in range(1, len(versions)+1)] or len(versions) > len(migrations):
                    raise RuntimeError("unsupported schema")
                for idx in range(len(versions), len(migrations)):
                    for statement in migrations[idx].strip().rstrip(";").split(";"):
                        db.execute(statement)
                    db.execute("INSERT INTO schema_migrations VALUES(?)", (idx+1,))
        except BaseException:
            self.close()
            raise

    @contextmanager
    def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def binding(self):
        return self.conn.execute(
            "SELECT account_id,workspace_id,room_id,dot_id FROM account_bindings").fetchone()

    def rows(self, sql, args=()):
        cursor = self.conn.cursor()
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, args)

    def meta(self, key):
        row = self.conn.execute("SELECT value FROM kv_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key, value):
        self.conn.execute("INSERT OR REPLACE INTO kv_meta VALUES(?,?)", (key, value))

    def close(self):
        self.conn.close()
