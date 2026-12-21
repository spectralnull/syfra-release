"""Local Discord preferences and delivery. No trading credentials or exchange requests."""
from contextlib import closing
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from .notification_events import READ_ERRORS, VENUES, sources
from .store import encode, now_ms

DAY = 86_400_000
WEBHOOK = re.compile(r"https://(?:discord|discordapp)\.com/api(?:/v[0-9]+)?/webhooks/([0-9]{1,20})/([A-Za-z0-9._-]{16,256})")


def database(root):
    folder = root / "notifications"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "discord.sqlite3"
    for item in (folder, path):
        if item.is_symlink() or item.resolve() != item:
            raise PermissionError
        if item.exists():
            if os.name == "nt":
                from windows_private import private_acl
                if not private_acl(item):
                    raise PermissionError
            elif item.stat().st_uid != os.geteuid() or item.stat().st_mode & 0o077:
                raise PermissionError
    if not path.exists():
        os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS channels(venue TEXT PRIMARY KEY, revision INTEGER NOT NULL,
          hook BLOB, open INTEGER, close INTEGER, status TEXT, last INTEGER);
        CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY, venue TEXT, kind TEXT, at INTEGER,
          message TEXT, due INTEGER, attempts INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS recent_delivery ON deliveries(at);
        CREATE TABLE IF NOT EXISTS paper_cursors(wallet TEXT PRIMARY KEY, last_fill INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS entry_terms(venue TEXT, id TEXT, seen INTEGER, quantity TEXT,
          leverage TEXT, margin TEXT, PRIMARY KEY(venue,id));
    """)
    with db:
        db.executemany("INSERT OR IGNORE INTO channels(venue,revision) VALUES(?,0)", [(v,) for v in VENUES])
    return db


def secret(raw, *, protect):
    if os.name == "nt":
        from codex_session import dpapi
        return dpapi(raw, protect=protect)
    return raw


def public(db):
    return {r["venue"]: dict(revision=r["revision"], configured=r["hook"] is not None,
                             open=r["open"] is not None, close=r["close"] is not None,
                             status=r["status"], last=r["last"])
            for r in db.execute("SELECT * FROM channels")}


def powered(root):
    try:
        return json.loads((root / "syfra-power.json").read_bytes())["phase"] == "on"
    except FileNotFoundError:
        return True
    except READ_ERRORS:
        return False


def discord(hook, message):
    match = WEBHOOK.fullmatch(hook)
    if not match:
        return 400, 0
    # Fixed HTTPS destination. No redirects, proxy, inherited auth or response body.
    path = "/api/webhooks/" + match[1] + "/" + match[2] + "?wait=true"
    with closing(HTTPSConnection("discord.com", timeout=4)) as connection:
        connection.request("POST", path, encode(message).encode(),
                           {"Content-Type": "application/json", "User-Agent": "Syfra/0.1"})
        response = connection.getresponse()
        retry = response.getheader("Retry-After", "")
        return response.status, int(retry) if re.fullmatch(r"[0-9]{1,6}", retry) else 0


def send(hook, message):
    try:
        return discord(secret(hook, protect=False).decode(), message)
    except (HTTPException, OSError, ValueError):
        return 503, 0


def configure(db, root, cmd, clock=now_ms):
    if cmd is None:
        return 200, public(db)
    invalid = (400, {"error": "Configuração de notificações inválida."})
    if not isinstance(cmd, dict) or cmd.get("venue") not in tuple(VENUES) or type(cmd.get("revision")) is not int:
        return invalid
    venue = cmd["venue"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM channels WHERE venue=?", (venue,)).fetchone()
        if old["revision"] != cmd["revision"]:
            return 409, {"error": "A configuração mudou. Reabra o sino antes de salvar."}
        if cmd.get("action") == "test" and set(cmd) == {"venue", "action", "revision"}:
            if not old["hook"]:
                return invalid
            if not powered(root):
                return 409, {"error": "Ligue os serviços do Syfra para testar."}
            status, _ = send(old["hook"], {"content": "Syfra · " + VENUES[venue] + " · Teste de notificações",
                                           "allowed_mentions": {"parse": []}})
            if not 200 <= status < 300:
                return 502, {"error": "O Discord não confirmou o teste. Confira o webhook e tente de novo."}
            return 200, public(db)
        if (cmd.get("action") != "save" or set(cmd) != {"venue", "action", "revision", "webhook", "open", "close"}
                or any(type(cmd[k]) is not bool for k in ("open", "close"))):
            return invalid
        url = cmd["webhook"]
        if url is None:
            hook = None
        elif url == "":
            hook = old["hook"]
        elif isinstance(url, str) and WEBHOOK.fullmatch(url):
            hook = secret(url.encode(), protect=True)
        else:
            return 400, {"error": "Use a URL HTTPS do webhook copiada do Discord."}
        if not hook and (cmd["open"] or cmd["close"]):
            return 400, {"error": "Informe um webhook para ativar os alertas."}
        now = clock()
        starts = {}
        for kind in ("open", "close"):
            keep = cmd[kind] and url == "" and old[kind] is not None
            starts[kind] = old[kind] if keep else now if cmd[kind] else None
            if not keep:
                db.execute("DELETE FROM deliveries WHERE venue=? AND kind=?", (venue, kind))
        if not any(starts.values()) or url != "":
            db.execute("DELETE FROM entry_terms WHERE venue=?", (venue,))
        db.execute("""UPDATE channels SET revision=revision+1,hook=?,open=?,close=?,status=NULL,last=NULL
                      WHERE venue=?""", (hook, starts["open"], starts["close"], venue))
        return 200, public(db)


def enqueue(db, root, live, channel, now):
    venue = channel["venue"]
    since = max(now - DAY, min(channel[k] for k in ("open", "close") if channel[k] is not None))
    events, failed = [], False
    previous = dict(db.execute("SELECT * FROM paper_cursors")) if venue == "paper" else {}
    cursors = previous.copy()
    saved = {r[0]: r[1:] for r in db.execute(
        "SELECT id,seen,quantity,leverage,margin FROM entry_terms WHERE venue=?", (venue,))}
    terms = saved.copy()
    try:
        for source in sources(root, live, venue, since, now, cursors, terms):
            try:
                events.extend(source)
            except READ_ERRORS:
                failed = True
    except READ_ERRORS:
        failed = True
    # Close every read transaction before writing to the independent delivery store.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if channel["revision"] != db.execute("SELECT revision FROM channels WHERE venue=?", (venue,)).fetchone()[0]:
            return
        db.executemany("INSERT OR REPLACE INTO paper_cursors VALUES(?,?)",
                       [(key, value) for key, value in cursors.items() if previous.get(key) != value])
        db.executemany("INSERT OR REPLACE INTO entry_terms VALUES(?,?,?,?,?,?)",
                       [(venue, key, *value) for key, value in terms.items() if saved.get(key) != value])
        db.executemany("DELETE FROM entry_terms WHERE venue=? AND id=?",
                       [(venue, key) for key in saved.keys() - terms.keys()])
        if failed:
            db.execute("UPDATE channels SET status='source' WHERE venue=?", (venue,))
        else:
            db.execute("UPDATE channels SET status=NULL WHERE venue=? AND status='source'", (venue,))
        for key, kind, at, message in events:
            if channel[kind] is not None and channel[kind] < at <= now:
                db.execute("""INSERT OR IGNORE INTO deliveries(id,venue,kind,at,message,due)
                              VALUES(?,?,?,?,?,?)""", (key, venue, kind, at, encode(message), now))


def deliver(db, root, venue, now):
    # Serialize only this private queue, never a ledger. A saved change or a
    # second server instance cannot send an old event to a replacement hook.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT d.*,c.hook FROM deliveries d JOIN channels c USING(venue)
                            WHERE venue=? AND due IS NOT NULL ORDER BY at,kind DESC,d.rowid LIMIT 1""",
                         (venue,)).fetchone()
        if not row or row["due"] > now or not powered(root):
            return False
        message = json.loads(row["message"])
        # Pending retries can contain an embed serialized by the previous release.
        for embed in message["embeds"]:
            if any(f["name"] == "Saldo da carteira" for f in embed["fields"]):
                embed.pop("footer", None)
            embed["fields"] = [f for f in embed["fields"] if f["name"] not in
                               ("PnL realizado bruto", "Saldo da carteira")]
        status, wait = send(row["hook"], message)
        result, due = "failed", None
        if 200 <= status < 300:
            result = "sent"
        elif (status == 429 or status >= 500) and row["attempts"] < 4:
            result = "retry"
            due = now + max(wait, 5 * 2 ** row["attempts"]) * 1000
        db.execute("""UPDATE deliveries SET due=?,attempts=attempts+1,message=?
                      WHERE id=?""", (due, encode(message) if due else None, row["id"]))
        db.execute("UPDATE channels SET status=?,last=? WHERE venue=?", (result, now, venue))
        return result == "sent"


def poll(db, root, live, clock=now_ms):
    if not powered(root):
        return
    now = clock()
    with db:
        db.execute("DELETE FROM deliveries WHERE at<=?", (now - DAY,))
        db.execute("DELETE FROM entry_terms WHERE seen<=?", (now - DAY,))
    channels = db.execute("SELECT * FROM channels WHERE open IS NOT NULL OR close IS NOT NULL").fetchall()
    for channel in channels:
        enqueue(db, root, live, channel, now)
    for channel in channels:
        for _ in range(5):
            if not deliver(db, root, channel["venue"], clock()):
                break


def main():
    os.umask(0o077)
    try:
        root, live = (Path(p).resolve() for p in sys.argv[1:3])
        with closing(database(root)) as db:
            if sys.argv[3] == "poll":
                if not db.execute("SELECT 1 FROM channels WHERE open IS NOT NULL OR close IS NOT NULL").fetchone():
                    print("inactive")
                    return
                poll(db, root, live)
                return
            raw = sys.stdin.buffer.read(4097)
            status, body = configure(db, root, json.loads(raw) if raw else None)
    except Exception:  # Never echo stdin, paths, URLs, server replies or transport exceptions.
        status, body = 503, {"error": "Notificações indisponíveis neste servidor."}
    print(encode(dict(status=status, body=body)))


if __name__ == "__main__":
    main()
