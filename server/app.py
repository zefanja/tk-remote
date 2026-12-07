"""tk-remote – Webapp zur Fernsteuerung von Timekpr-nExT.

Die Rechner (Agents) holen sich regelmäßig die gewünschte Konfiguration ab
(Pull-Modell) und melden den aktuellen Stand zurück.
"""
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

DB_PATH = os.environ.get("DB_PATH", "/data/tk-remote.db")
APP_USER = os.environ.get("APP_USER", "admin")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
AGENT_TOKEN = os.environ.get("AGENT_TOKEN", "")
STATIC = Path(__file__).parent / "static"

if not APP_PASSWORD or not AGENT_TOKEN:
    raise SystemExit("APP_PASSWORD und AGENT_TOKEN müssen gesetzt sein")

app = FastAPI(title="tk-remote", docs_url=None, redoc_url=None)
security = HTTPBasic()

LOCKOUT_TYPES = {"lock", "suspend", "suspendwake", "terminate", "kill", "shutdown"}


# ---------------------------------------------------------------- Datenbank
@contextmanager
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS hosts (
                name TEXT PRIMARY KEY,
                last_seen REAL,
                report TEXT
            );
            CREATE TABLE IF NOT EXISTS user_config (
                host TEXT, user TEXT,
                version INTEGER NOT NULL,
                config TEXT NOT NULL,
                PRIMARY KEY (host, user)
            );
            CREATE TABLE IF NOT EXISTS commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                host TEXT, user TEXT,
                op TEXT, seconds INTEGER,
                created REAL, acked REAL, error TEXT
            );
            """
        )


init_db()


# ---------------------------------------------------------------- Auth
def require_user(cred: HTTPBasicCredentials = Depends(security)):
    ok = secrets.compare_digest(cred.username, APP_USER) and secrets.compare_digest(
        cred.password, APP_PASSWORD
    )
    if not ok:
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})


def require_agent(authorization: str = Header("")):
    if not secrets.compare_digest(authorization, f"Bearer {AGENT_TOKEN}"):
        raise HTTPException(401)


# ---------------------------------------------------------------- Modelle
class UserConfig(BaseModel):
    # Minuten pro Wochentag, "1" = Montag … "7" = Sonntag; None = Tag gesperrt
    days: dict[str, int | None] = Field(default_factory=dict)
    hour_from: int = Field(0, ge=0, le=23)
    hour_to: int = Field(24, ge=1, le=24)  # exklusiv
    lockout: str = "terminate"


class Adjust(BaseModel):
    op: str  # "+", "-", "="
    minutes: int = Field(ge=0, le=24 * 60)


class Report(BaseModel):
    host: str
    users: dict[str, dict] = {}
    applied_versions: dict[str, int] = {}
    acked: list[int] = []
    errors: dict[str, str] = {}  # cmd-id oder "config:<user>" -> Fehlertext
    agent_version: str = ""


# ---------------------------------------------------------------- UI
@app.get("/", dependencies=[Depends(require_user)])
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/api/state", dependencies=[Depends(require_user)])
def state():
    with db() as con:
        hosts = {}
        for h in con.execute("SELECT * FROM hosts ORDER BY name"):
            rep = json.loads(h["report"] or "{}")
            hosts[h["name"]] = {
                "last_seen": h["last_seen"],
                "agent_version": rep.get("agent_version", ""),
                "applied_versions": rep.get("applied_versions", {}),
                "errors": rep.get("errors", {}),
                "users": {u: {"info": info} for u, info in rep.get("users", {}).items()},
            }
        for c in con.execute("SELECT * FROM user_config"):
            u = hosts.setdefault(c["host"], {"users": {}, "applied_versions": {}})["users"].setdefault(
                c["user"], {"info": {}}
            )
            u["config"] = json.loads(c["config"])
            u["version"] = c["version"]
        for c in con.execute(
            "SELECT * FROM commands WHERE acked IS NULL OR acked > ? ORDER BY id", (time.time() - 3600,)
        ):
            u = hosts.get(c["host"], {}).get("users", {}).get(c["user"])
            if u is not None:
                u.setdefault("commands", []).append(dict(c))
    return {"now": time.time(), "hosts": hosts}


@app.put("/api/hosts/{host}/users/{user}/config", dependencies=[Depends(require_user)])
def set_config(host: str, user: str, cfg: UserConfig):
    if cfg.lockout not in LOCKOUT_TYPES:
        raise HTTPException(400, "Unbekannter Sperrtyp")
    if cfg.hour_to <= cfg.hour_from:
        raise HTTPException(400, "Uhrzeit 'bis' muss nach 'von' liegen")
    days = {str(d): cfg.days.get(str(d)) for d in range(1, 8)}
    if all(v is None for v in days.values()):
        raise HTTPException(400, "Mindestens ein Tag muss erlaubt sein")
    for v in days.values():
        if v is not None and not 0 <= v <= 1440:
            raise HTTPException(400, "Minuten müssen zwischen 0 und 1440 liegen")
    cfg.days = days
    with db() as con:
        row = con.execute("SELECT version FROM user_config WHERE host=? AND user=?", (host, user)).fetchone()
        version = (row["version"] if row else 0) + 1
        con.execute(
            "INSERT OR REPLACE INTO user_config (host, user, version, config) VALUES (?,?,?,?)",
            (host, user, version, cfg.model_dump_json()),
        )
    return {"version": version}


@app.post("/api/hosts/{host}/users/{user}/adjust", dependencies=[Depends(require_user)])
def adjust(host: str, user: str, a: Adjust):
    if a.op not in {"+", "-", "="}:
        raise HTTPException(400, "op muss +, - oder = sein")
    with db() as con:
        cur = con.execute(
            "INSERT INTO commands (host, user, op, seconds, created) VALUES (?,?,?,?,?)",
            (host, user, a.op, a.minutes * 60, time.time()),
        )
    return {"id": cur.lastrowid}


@app.delete("/api/commands/{cmd_id}", dependencies=[Depends(require_user)])
def cancel_command(cmd_id: int):
    with db() as con:
        con.execute("DELETE FROM commands WHERE id=? AND acked IS NULL", (cmd_id,))
    return {"ok": True}


@app.delete("/api/hosts/{host}", dependencies=[Depends(require_user)])
def delete_host(host: str):
    with db() as con:
        for t in ("hosts", "user_config", "commands"):
            col = "name" if t == "hosts" else "host"
            con.execute(f"DELETE FROM {t} WHERE {col}=?", (host,))
    return {"ok": True}


# ---------------------------------------------------------------- Agent-API
@app.get("/agent/poll", dependencies=[Depends(require_agent)])
def agent_poll(host: str):
    with db() as con:
        configs = {
            r["user"]: {"version": r["version"], "config": json.loads(r["config"])}
            for r in con.execute("SELECT * FROM user_config WHERE host=?", (host,))
        }
        cmds = [
            {"id": r["id"], "user": r["user"], "op": r["op"], "seconds": r["seconds"]}
            for r in con.execute("SELECT * FROM commands WHERE host=? AND acked IS NULL ORDER BY id", (host,))
        ]
    return {"configs": configs, "commands": cmds}


@app.post("/agent/report", dependencies=[Depends(require_agent)])
def agent_report(rep: Report):
    now = time.time()
    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO hosts (name, last_seen, report) VALUES (?,?,?)",
            (rep.host, now, rep.model_dump_json(exclude={"acked"})),
        )
        for cid in rep.acked:
            con.execute(
                "UPDATE commands SET acked=?, error=? WHERE id=? AND host=?",
                (now, rep.errors.get(str(cid)), cid, rep.host),
            )
    return {"ok": True}


@app.get("/healthz")
def healthz():
    return {"ok": True}
