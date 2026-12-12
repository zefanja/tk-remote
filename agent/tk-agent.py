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
import time
import urllib.request

VERSION = "1.9"
CONF_PATH = os.environ.get("TK_AGENT_CONF", "/etc/tk-agent.conf")
STATE_PATH = os.environ.get("TK_AGENT_STATE", "/var/lib/tk-agent/state.json")
TIMEKPRA = os.environ.get("TIMEKPRA", "timekpra")
TK_CONFIG_GLOB = os.environ.get("TK_CONFIG_GLOB", "/var/lib/timekpr/config/timekpr.*.conf")
SYSTEMCTL = os.environ.get("SYSTEMCTL", "systemctl")
TK_SERVICE = "timekpr.service"
# Overrides in /usr/local/share/applications haben Vorrang vor /usr/share/applications
# und überleben Paket-Updates.
APPS_DIR = os.environ.get("TK_APPS_DIR", "/usr/local/share/applications")
ADMIN_LAUNCHERS = {
    "timekpr-admin.desktop": ("Timekpr-nExT Control Panel", "/usr/bin/timekpra"),
    "timekpr-admin-su.desktop": ("(SU) Timekpr-nExT Control Panel", "pkexec /usr/bin/timekpra"),
}
OVERRIDE_MARKER = "# tk-agent: Starter ausgeblendet"


def systemctl(*args):
    return subprocess.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=60)


def _service_state():
    return systemctl("is-active", TK_SERVICE).stdout.strip()  # active, activating, inactive, failed …


def _stop_reason():
    """Warum ist der Dienst nicht aktiv? (für die Anzeige in der Webapp)"""
    props = dict(
        line.split("=", 1)
        for line in systemctl("show", "-p", "ActiveState,Result,ExecMainStatus,InactiveEnterTimestamp", TK_SERVICE)
        .stdout.splitlines() if "=" in line
    )
    parts = [f"Zustand {props.get('ActiveState', '?')}"]
    if props.get("Result") not in (None, "", "success"):
        parts.append(f"Ergebnis {props['Result']}")
    if props.get("ExecMainStatus") not in (None, "", "0"):
        parts.append(f"Exit-Code {props['ExecMainStatus']}")
    if props.get("InactiveEnterTimestamp"):
        parts.append(f"gestoppt {props['InactiveEnterTimestamp']}")
    return ", ".join(parts)


def ensure_service():
    """timekpr-Dienst prüfen; falls nötig aktivieren und neu starten."""
    notes = []
    if systemctl("is-enabled", "--quiet", TK_SERVICE).returncode != 0:
        systemctl("unmask", TK_SERVICE)
        systemctl("enable", TK_SERVICE)
        notes.append("wieder aktiviert")
    suffix = lambda: f" ({', '.join(notes)})" if notes else ""
    # Startet der Dienst gerade (z. B. kurz nach dem Hochfahren)? Dann abwarten statt neu starten.
    for _ in range(30):
        if _service_state() not in ("activating", "reloading", "deactivating"):
            break
        time.sleep(1)
    if _service_state() == "active":
        return "active" + suffix()
    notes.append(_stop_reason())
    systemctl("reset-failed", TK_SERVICE)
    r = systemctl("restart", TK_SERVICE)
    for _ in range(15):
        time.sleep(1)
        if _service_state() == "active":
            return "restarted" + suffix()
    detail = (r.stderr or r.stdout or "").strip().splitlines()
    return "failed: " + (detail[-1] if detail else "Dienst startet nicht") + suffix()


def set_admin_gui_hidden(hide):
    """Starter des Timekpr-Control-Panels im Menü aus- oder wieder einblenden."""
    os.makedirs(APPS_DIR, exist_ok=True)
    for fname, (name, exe) in ADMIN_LAUNCHERS.items():
        path = os.path.join(APPS_DIR, fname)
        if hide:
            content = (
                f"[Desktop Entry]\n{OVERRIDE_MARKER}\nType=Application\nName={name}\n"
                f"Exec={exe}\nNoDisplay=true\nHidden=true\n"
            )
            try:
                with open(path) as f:
                    if f.read() == content:
                        continue
            except FileNotFoundError:
                pass
            with open(path, "w") as f:
                f.write(content)
            os.chmod(path, 0o644)
        elif os.path.exists(path):
            with open(path) as f:
                ours = OVERRIDE_MARKER in f.read()
            if ours:
                os.remove(path)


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
    """Gespeicherte Konfiguration + Live-Werte des Benutzers.

    --userinfo liefert beides (Live-Werte ACTUAL_* nur bei aktiver Sitzung);
    --userinfort liefert NUR die Live-Werte und wird deshalb nicht verwendet.
    """
    info = {}
    try:
        out = tk("--userinfo", user)
    except (RuntimeError, subprocess.TimeoutExpired):
        return info
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            k, v = k.strip(), v.strip()
            if k.isupper():
                info[k] = int(v) if v.lstrip("-").isdigit() else v
    live = isinstance(info.get("ACTUAL_TIME_SPENT_DAY"), int)
    info["_live"] = live
    if live:
        # Gespeicherte Werte hinken der laufenden Sitzung hinterher → mit Live-Werten aktualisieren.
        # ACTUAL_TIME_LEFT_DAY berücksichtigt bereits Tages-, Wochen- und Monatslimit.
        delta = info["ACTUAL_TIME_SPENT_DAY"] - info.get("TIME_SPENT_DAY", info["ACTUAL_TIME_SPENT_DAY"])
        info["TIME_SPENT_DAY"] = info["ACTUAL_TIME_SPENT_DAY"]
        for k in ("TIME_SPENT_WEEK", "TIME_SPENT_MONTH"):
            if isinstance(info.get(k), int):
                info[k] += max(0, delta)
        if isinstance(info.get("ACTUAL_TIME_LEFT_DAY"), int):
            info["TIME_LEFT_DAY"] = info["ACTUAL_TIME_LEFT_DAY"]
        if isinstance(info.get("ACTUAL_PLAYTIME_LEFT_DAY"), int) and str(info.get("PLAYTIME_ENABLED")) == "True":
            info["PLAYTIME_LEFT_DAY"] = info["ACTUAL_PLAYTIME_LEFT_DAY"]
    return info


USAGE_KEYS = {
    "spent_day": "TIME_SPENT_DAY",
    "spent_week": "TIME_SPENT_WEEK",
    "spent_month": "TIME_SPENT_MONTH",
    "left_day": "TIME_LEFT_DAY",
    "playtime_spent_day": "PLAYTIME_SPENT_DAY",
    "playtime_left_day": "PLAYTIME_LEFT_DAY",
    "week_limit": "LIMIT_PER_WEEK",
    "month_limit": "LIMIT_PER_MONTH",
}


def usage_from_info(info):
    """Verbrauchte/verbleibende Zeit in Sekunden aus der timekpra-Ausgabe."""
    return {k: info[v] for k, v in USAGE_KEYS.items() if isinstance(info.get(v), int)}


def week_id(d=None):
    """Kalenderwoche wie Timekpr (Woche beginnt Montag)."""
    y, w, _ = (d or datetime.date.today()).isocalendar()
    return f"{y}-W{w:02d}"


def month_id(d=None):
    return (d or datetime.date.today()).strftime("%Y-%m")


# Zeiträume mit Kontingent: Höchstwert (= unbegrenzt, Timekpr-Standard), timekpra-Option, Perioden-ID
PERIODS = {
    "week": (7 * 86400, "--settimelimitweek", week_id),
    "month": (31 * 86400, "--settimelimitmonth", month_id),
}


def period_bonus(state, period, user):
    """Extrazeit des laufenden Zeitraums in Sekunden (verfällt beim Wechsel)."""
    b = state.setdefault(f"{period}_bonus", {}).get(user)
    current = PERIODS[period][2]()
    return b["seconds"] if b and b.get("period", b.get("week")) == current else 0


def apply_period_limit(state, period, user):
    """Limit = Basis aus der Konfiguration + Extrazeit des laufenden Zeitraums."""
    maximum, flag, _ = PERIODS[period]
    base = state.setdefault(f"{period}_base", {}).get(user)
    limit = maximum if base is None else max(0, min(base + period_bonus(state, period, user), maximum))
    tk(flag, user, limit)


def apply_config(user, cfg, state):
    days = cfg["days"]
    allowed = [d for d in range(1, 8) if days.get(str(d)) is not None]
    limits = [int(days[str(d)]) * 60 for d in allowed]
    tk("--setalloweddays", user, ";".join(map(str, allowed)))
    tk("--settimelimits", user, ";".join(map(str, limits)))
    hours = range(int(cfg.get("hour_from", 0)), int(cfg.get("hour_to", 24)))
    tk("--setallowedhours", user, "ALL", ";".join(map(str, hours)))
    tk("--setlockouttype", user, cfg.get("lockout", "terminate"))
    if cfg.get("playtime"):
        apply_playtime(user, cfg["playtime"])
    # Wochen- und Monatslimit gelten zusätzlich zu den Tageslimits (None = unbegrenzt).
    # Alte Konfigurationen mit "mode": nur das Limit des gewählten Modus.
    mode = cfg.get("mode")
    for period in PERIODS:
        value = cfg.get(f"{period}_limit") if mode in (None, "day", period) else None
        state.setdefault(f"{period}_base", {})[user] = int(value) * 60 if value is not None else None
        apply_period_limit(state, period, user)


def apply_playtime(user, pt):
    """PlayTime-Einstellungen setzen (wie im Timekpr-Control-Panel)."""
    b = lambda v: "true" if v else "false"
    days = pt.get("days", {})
    allowed = [d for d in range(1, 8) if days.get(str(d)) is not None]
    if allowed:
        tk("--setplaytimealloweddays", user, ";".join(map(str, allowed)))
        tk("--setplaytimelimits", user, ";".join(str(int(days[str(d)]) * 60) for d in allowed))
    acts = ";".join(f"{a['mask']}[{a['desc']}]" if a.get("desc") else a["mask"] for a in pt.get("activities", []))
    tk("--setplaytimeactivities", user, acts)
    tk("--setplaytimelimitoverride", user, b(pt.get("override")))
    tk("--setplaytimeunaccountedintervalsflag", user, b(pt.get("unaccounted")))
    tk("--setplaytimeenabled", user, b(pt.get("enabled")))


def apply_adjustment(cmd, state):
    """Zeitkorrektur anwenden.

    Befehle, die beim ausgeschalteten Rechner aufgelaufen sind, verfallen:
    der Tagesanteil nur am Tag der Erstellung, Woche/Monat nur im selben Zeitraum.
    """
    user, op, secs = cmd["user"], cmd["op"], int(cmd["seconds"])
    scope = cmd.get("scope")
    today = datetime.date.today()
    created = datetime.date.fromtimestamp(cmd["created"]) if cmd.get("created") else today
    same_day = created == today
    expired = RuntimeError(f"verfallen – Rechner war am {created.strftime('%d.%m.')} nicht erreichbar")

    def add_bonus(p):
        bonus = period_bonus(state, p, user) + (secs if op == "+" else -secs)
        state[f"{p}_bonus"][user] = {"period": PERIODS[p][2](), "seconds": bonus}
        apply_period_limit(state, p, user)

    if scope == "playtime":
        if not same_day:
            raise expired
        tk("--setplaytimeleft", user, op, secs)
    elif scope == "all" and op in "+-":
        # Extrazeit soll nutzbar sein, egal welches Limit gerade greift: Tag, Woche und Monat anpassen
        applied = False
        if same_day:
            tk("--settimeleft", user, op, secs)
            applied = True
        for p, (_, _, pid) in PERIODS.items():
            if state.get(f"{p}_base", {}).get(user) is not None and pid(created) == pid():
                add_bonus(p)
                applied = True
        if not applied:
            raise expired
    elif scope in PERIODS and op in "+-":  # ältere Befehle
        if state.get(f"{scope}_base", {}).get(user) is None or PERIODS[scope][2](created) != PERIODS[scope][2]():
            raise expired
        add_bonus(scope)
    else:
        if not same_day:
            raise expired
        tk("--settimeleft", user, op, secs)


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

    # 0. Lokale Selbstheilung – läuft auch, wenn der Server nicht erreichbar ist
    service = ensure_service()
    if service != "active":
        state["service_event"] = {"time": time.time(), "status": service}
    try:
        set_admin_gui_hidden(conf.get("hide_admin_gui", True))
    except Exception as e:
        errors["gui"] = f"Starter ausblenden fehlgeschlagen: {e}"
    save_json(STATE_PATH, state)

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
            apply_config(user, entry["config"], state)
            state["versions"][user] = entry["version"]
        except Exception as e:
            errors[f"config:{user}"] = str(e)

    # 1b. Wochen-/Monatswechsel: Extrazeit verfällt, Basislimit wiederherstellen
    for period, (_, _, current_id) in PERIODS.items():
        for user, b in list(state.get(f"{period}_bonus", {}).items()):
            if b.get("period", b.get("week")) != current_id():
                del state[f"{period}_bonus"][user]
                if user in users and b.get("seconds"):
                    try:
                        apply_period_limit(state, period, user)
                    except Exception as e:
                        errors[f"config:{user}"] = str(e)

    # 2. Einmalige Zeitkorrekturen (Extrazeit, sperren)
    for cmd in remote.get("commands", []):
        cid = cmd["id"]
        if cid not in state["applied_cmds"]:
            try:
                if cmd["user"] not in users:
                    raise RuntimeError("Benutzer ist in Timekpr nicht bekannt")
                apply_adjustment(cmd, state)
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
        "usage": {
            u: {**usage_from_info(i), **{f"{p}_bonus": period_bonus(state, p, u) for p in PERIODS}}
            for u, i in infos.items()
        },
        "applied_versions": state["versions"],
        "acked": acked,
        "errors": errors,
        "agent_version": VERSION,
        "service": service,
        "service_event": state.get("service_event"),
    }
    request(conf, "POST", "/agent/report", report)


if __name__ == "__main__":
    main()
