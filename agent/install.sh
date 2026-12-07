#!/bin/sh
# Installation des tk-agent auf einem Rechner mit Timekpr-nExT
# Aufruf: sudo ./install.sh https://zeit.example.lan TOKEN [Rechnername]
set -e
[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo ausführen"; exit 1; }
[ -n "$2" ] || { echo "Aufruf: sudo $0 SERVER-URL AGENT-TOKEN [RECHNERNAME]"; exit 1; }
command -v timekpra >/dev/null || { echo "timekpra nicht gefunden – erst timekpr-next installieren"; exit 1; }

DIR=$(dirname "$0")
install -m 755 "$DIR/tk-agent.py" /usr/local/bin/tk-agent.py
install -m 644 "$DIR/tk-agent.service" "$DIR/tk-agent.timer" /etc/systemd/system/

HOST=${3:-$(hostname)}
umask 077
cat > /etc/tk-agent.conf <<EOF
{
  "server": "$1",
  "token": "$2",
  "host": "$HOST"
}
EOF
chmod 600 /etc/tk-agent.conf

systemctl daemon-reload
systemctl enable --now tk-agent.timer
/usr/bin/python3 /usr/local/bin/tk-agent.py && echo "OK – $HOST hat sich beim Server gemeldet."
