#!/usr/bin/env python3
"""tk-agent – holt die Timekpr-Konfiguration vom tk-remote-Server und wendet sie an.

Läuft als root (systemd-Timer), nutzt nur die Python-Standardbibliothek.
Konfiguration: /etc/tk-agent.conf (JSON)
"""
import datetime
import glob
import json
import os
import socket
import subprocess
import sys
import urllib.request

VERSION = "1.2"
CONF_PATH = os.environ.get("TK_AGENT_CONF", "/etc/tk-agent.conf")
STATE_PATH = os.environ.get("TK_AGENT_STATE", "/var/lib/tk-agent/state.json")
TIMEKPRA = os.environ.get("TIMEKPRA", "timekpra")
TK_CONFIG_GLOB = os.environ.get("TK_CONFIG_GLOB", "/var/lib/timekpr/config/timekpr.*.conf")


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def tk(*args):
    """timekpra aufrufen; wirft RuntimeError bei Fehler."""
    p = subprocess.run([TIMEKPRA, *map(str, args)], capture_output=True, text=True, timeout=30)
    out = (p.stdout + p.stderr).strip()
    if p.returncode != 0 or "error" in out.lower() or "failed" in out.lower():
        raise RuntimeError(f"timekpra {' '.join(map(str, args))}: {out or 'rc=' + str(p.returncode)}")
    return out


def known_users(conf):
    if conf.get("users"):
        return list(conf["users"])
    users = []
    for path in glob.glob(TK_CONFIG_GLOB):
        name = os.path.basename(path)[len("timekpr."):-len(".conf")]
        if name and name != "root":
            users.append(name)
    return sorted(users)


def user_info(user):
    info = {}
    for flag in ("--userinfort", "--userinfo"):  # rt = Live-Werte, nur bei aktiver Sitzung
        try:
            out = tk(flag, user)
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                k, v = k.strip(), v.strip()
                if k.isupper():
                    info[k] = int(v) if v.lstrip("-").isdigit() else v
        if info:
            info["_live"] = flag == "--userinfort"
            break
    return info


USAGE_KEYS = {
    "spent_day": "TIME_SPENT_DAY",
    "spent_week": "TIME_SPENT_WEEK",
    "spent_month": "TIME_SPENT_MONTH",
    "left_day": "TIME_LEFT_DAY",
    "playtime_spent_day": "PLAYTIME_SPENT_DAY",
    "playtime_left_day": "PLAYTIME_LEFT_DAY",
}


def usage_from_info(info):
    """Verbrauchte/verbleibende Zeit in Sekunden aus der timekpra-Ausgabe."""
    return {k: info[v] for k, v in USAGE_KEYS.items() if isinstance(info.get(v), int)}


def apply_config(user, cfg):
    days = cfg["days"]
    allowed = [d for d in range(1, 8) if days.get(str(d)) is not None]
    limits = [int(days[str(d)]) * 60 for d in allowed]
    tk("--setalloweddays", user, ";".join(map(str, allowed)))
    tk("--settimelimits", user, ";".join(map(str, limits)))
    hours = range(int(cfg.get("hour_from", 0)), int(cfg.get("hour_to", 24)))
    tk("--setallowedhours", user, "ALL", ";".join(map(str, hours)))
    tk("--setlockouttype", user, cfg.get("lockout", "terminate"))
    # Wochenkontingent; ohne Kontingent volle Woche = unbegrenzt (Timekpr-Standard)
    week = cfg.get("week_limit") if cfg.get("mode") == "week" else None
    tk("--settimelimitweek", user, int(week) * 60 if week is not None else 7 * 86400)


def request(conf, method, path, body=None):
    url = conf["server"].rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + conf["token"])
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def main():
    conf = load_json(CONF_PATH, None)
    if not conf:
        sys.exit(f"Konfiguration fehlt: {CONF_PATH}")
    host = conf.get("host") or socket.gethostname()
    state = load_json(STATE_PATH, {"versions": {}, "applied_cmds": []})
    errors, acked = {}, []

    try:
        remote = request(conf, "GET", "/agent/poll?host=" + urllib.request.quote(host))
    except Exception as e:  # Server nicht erreichbar → Timekpr läuft lokal einfach weiter
        sys.exit(f"Server nicht erreichbar: {e}")

    users = set(known_users(conf))

    # 1. Gewünschte Konfiguration anwenden (nur wenn neue Version)
    for user, entry in remote.get("configs", {}).items():
        if user not in users:
            errors[f"config:{user}"] = "Benutzer ist in Timekpr nicht bekannt"
            continue
        if entry["version"] <= state["versions"].get(user, 0):
            continue
        try:
            apply_config(user, entry["config"])
            state["versions"][user] = entry["version"]
        except Exception as e:
            errors[f"config:{user}"] = str(e)

    # 2. Einmalige Zeitkorrekturen (Extrazeit, sperren)
    for cmd in remote.get("commands", []):
        cid = cmd["id"]
        if cid not in state["applied_cmds"]:
            try:
                if cmd["user"] not in users:
                    raise RuntimeError("Benutzer ist in Timekpr nicht bekannt")
                tk("--settimeleft", cmd["user"], cmd["op"], cmd["seconds"])
            except Exception as e:
                errors[str(cid)] = str(e)
            state["applied_cmds"] = (state["applied_cmds"] + [cid])[-500:]
        acked.append(cid)
    save_json(STATE_PATH, state)

    # 3. Stand zurückmelden
    infos = {u: user_info(u) for u in sorted(users)}
    report = {
        "host": host,
        "date": datetime.date.today().isoformat(),  # lokales Datum des Rechners
        "users": infos,
        "usage": {u: usage_from_info(i) for u, i in infos.items()},
        "applied_versions": state["versions"],
        "acked": acked,
        "errors": errors,
        "agent_version": VERSION,
    }
    request(conf, "POST", "/agent/report", report)


if __name__ == "__main__":
    main()
