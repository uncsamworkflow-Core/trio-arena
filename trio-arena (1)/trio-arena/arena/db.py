"""One SQLite file. The events table is append-only and hash-chained; accounts and trades can be rebuilt from it."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from decimal import Decimal

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, t INTEGER, acct TEXT, kind TEXT, symbol TEXT, trade TEXT,
  data TEXT, prev TEXT, hash TEXT);
CREATE INDEX IF NOT EXISTS ev_acct ON events(acct, id);
CREATE INDEX IF NOT EXISTS ev_trade ON events(trade, id);
CREATE TABLE IF NOT EXISTS trades(id TEXT PRIMARY KEY, acct TEXT, symbol TEXT, side INTEGER, opened INTEGER,
  closed INTEGER, data TEXT);
CREATE INDEX IF NOT EXISTS tr_acct ON trades(acct, opened);
CREATE TABLE IF NOT EXISTS equity(acct TEXT, t INTEGER, equity REAL, PRIMARY KEY(acct, t));
CREATE TABLE IF NOT EXISTS candles(market TEXT, symbol TEXT, tf TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL,
  qv REAL, tbq REAL, PRIMARY KEY(market, symbol, tf, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding(symbol TEXT, t INTEGER, rate REAL, mark REAL, PRIMARY KEY(symbol, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""
GENESIS = "0" * 64


def enc(o):
    if isinstance(o, Decimal):
        return format(o, "f")
    if hasattr(o, "item"):
        return o.item()
    raise TypeError(type(o))


def dumps(o) -> str:
    return json.dumps(o, sort_keys=True, default=enc, separators=(",", ":"))


def link(prev, t, acct, kind, symbol, trade, data) -> str:
    return hashlib.sha256("|".join([prev, str(t), acct or "", kind, symbol or "", trade or "", data]).encode()).hexdigest()


class DB:
    def __init__(self, path=":memory:"):
        self.path, self.lock = path, threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        r = self.con.execute("SELECT id, hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
        self.last_id, self.last_hash = (r["id"], r["hash"]) if r else (0, GENESIS)
        self.depth = 0

    def __enter__(self):                    # one engine step = one transaction: all of it is stored, or none
        self.lock.acquire()
        if self.depth == 0:
            self.con.execute("BEGIN")
            self.mark = (self.last_id, self.last_hash)
        self.depth += 1
        return self

    def __exit__(self, et, ev, tb):
        self.depth -= 1
        if self.depth == 0:
            self.con.execute("ROLLBACK" if et else "COMMIT")
            if et:
                self.last_id, self.last_hash = self.mark
        self.lock.release()

    def x(self, q, p=()):
        with self.lock:
            return self.con.execute(q, p)

    def q(self, q, p=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(q, p)]

    def many(self, q, rows):
        with self:
            self.con.executemany(q, rows)

    # events ------------------------------------------------------------------
    def event(self, t, acct, kind, symbol, trade, data) -> dict:
        """Returns the data exactly as it is stored, so live state and a rebuild from disk see the same values."""
        s = dumps(data)
        with self.lock:
            h = link(self.last_hash, t, acct, kind, symbol, trade, s)
            self.con.execute("INSERT INTO events(t,acct,kind,symbol,trade,data,prev,hash) VALUES(?,?,?,?,?,?,?,?)",
                             (t, acct, kind, symbol, trade, s, self.last_hash, h))
            self.last_hash = h
            self.last_id += 1
        return json.loads(s)

    def events(self, acct=None, trade=None, kinds=None, after=0, limit=None, desc=False, symbol=None):
        w, p = ["id>?"], [after]
        for c, v in (("acct", acct), ("trade", trade), ("symbol", symbol)):
            if v:
                w.append(f"{c}=?"); p.append(v)
        if kinds:
            w.append(f"kind IN ({','.join('?' * len(kinds))})"); p += list(kinds)
        q = f"SELECT id,t,acct,kind,symbol,trade,data FROM events WHERE {' AND '.join(w)} ORDER BY id {'DESC' if desc else ''}"
        if limit:
            q += f" LIMIT {int(limit)}"
        return [{**r, "data": json.loads(r["data"])} for r in self.q(q, p)]

    def verify_chain(self):
        prev, n = GENESIS, 0
        with self.lock:
            for r in self.con.execute("SELECT * FROM events ORDER BY id"):
                if r["prev"] != prev or link(prev, r["t"], r["acct"], r["kind"], r["symbol"], r["trade"], r["data"]) != r["hash"]:
                    return False, r["id"]
                prev = r["hash"]; n += 1
        return True, n

    # key/value -----------------------------------------------------------------
    def get(self, k, default=None):
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r[0]["v"]) if r else default

    def set(self, k, v):
        self.x("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, dumps(v)))
