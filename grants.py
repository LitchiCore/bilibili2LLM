"""Shared grant storage. Local pairing does not need the OAuth service environment."""
import hashlib, json, os, sqlite3, time

DB = sqlite3.connect(os.environ["STATE_DIRECTORY"] + "/grants.sqlite", isolation_level=None)
DB.execute("CREATE TABLE IF NOT EXISTS grants(k TEXT PRIMARY KEY,kind TEXT,expires INT,data TEXT)")
clock = time.time

def key(v):
    return hashlib.sha256(v.encode()).hexdigest()

def put(kind, v, life, **data):
    DB.execute("DELETE FROM grants WHERE expires<=?", (clock(),))
    DB.execute("INSERT INTO grants VALUES (?,?,?,?)", (key(v),kind,clock()+life,json.dumps(data)))

def get(kind, v, consume=False):
    if not isinstance(v,str) or not v:
        return None
    op = "DELETE FROM" if consume else "SELECT data FROM"
    row = DB.execute(f"{op} grants WHERE k=? AND kind=? AND expires>?" +
                     (" RETURNING data" if consume else ""), (key(v),kind,clock())).fetchone()
    return json.loads(row[0]) if row else None
