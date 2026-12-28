#!/usr/bin/env bash
# What somebody who helps with D-aquila asks for first, for the day on which its pages do not open: sudo bash scripts/install.sh --support
# It only reads, sends nothing anywhere, and also works when D-aquila or Docker do not run. The page makes a fuller one (backend/support.py).
set -u

INSTALL_DIR="${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Of these settings the value is told too. Of every other one only the name: it may be a person, a password or a secret address.
TOLD=" D_AQUILA_MODE D_AQUILA_PROMETHEUS_URL D_AQUILA_PROMETHEUS_PORT D_AQUILA_PROMETHEUS_BIND D_AQUILA_PROMETHEUS_DAYS D_AQUILA_PROMETHEUS_MOST D_AQUILA_BUNDLED_PROMETHEUS D_AQUILA_COMMAND_TIMEOUT
  D_AQUILA_AUTH_MODE D_AQUILA_AUTH_SESSION_SECONDS D_AQUILA_COOKIE_SECURE COMPOSE_FILE D_AQUILA_COLLECT D_AQUILA_ENABLE_SUBMIT D_AQUILA_HOME_DIR D_AQUILA_HOME_PROPAGATION D_AQUILA_MAX_UPLOAD_GB D_AQUILA_BIND
  D_AQUILA_TLS D_AQUILA_TLS_PORT D_AQUILA_LOGIN D_AQUILA_EXPORTER_MODE D_AQUILA_LOGIN_MAX_FAILURES D_AQUILA_LOGIN_BLOCK_MINUTES D_AQUILA_ENABLE_JUPYTER D_AQUILA_JUPYTER_SETUP D_AQUILA_JUPYTER_PORTS
  D_AQUILA_WATCH_DISKS D_AQUILA_HOST_SLURM_FALLBACK D_AQUILA_NODE_EXPORTER_PORT D_AQUILA_DCGM_EXPORTER_PORT D_AQUILA_COPY_DIR D_AQUILA_RUN_DIRS "

# A file system or a Docker that hangs must not take this along.
ask() {
  timeout -k 2 8 "$@" 2>&1 || echo "($1 did not work, or gave no answer)"
}

part() {
  printf '\n== %s\n' "$1"
}

setting() {
  sed -n "s/^$1=//p" "$INSTALL_DIR/.env" 2>/dev/null | tail -n 1 | tr -d "\"'"
}

settings() {
  local line name
  [ -r "$INSTALL_DIR/.env" ] || { echo "(there is no $INSTALL_DIR/.env)"; return; }
  while IFS= read -r line || [ -n "$line" ]; do
    name="${line%%=*}"
    [[ "$name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ && "$line" == *=* ]] || continue
    # Every blank and every new line parts two names.
    if [[ "$(printf '%s' "$TOLD" | tr -s '[:space:]' ' ')" == *" $name "* ]]; then echo "$line"; else echo "$name=(set, value left out)"; fi
  done < "$INSTALL_DIR/.env"
}

# The names of people on this server, each in a line. Not those of the system, which stand in every log.
people() {
  setting D_AQUILA_ADMIN_USERS | tr ', ' '\n\n'
  # An LDAP server with many accounts, or one that is away, is not waited for long.
  timeout -k 2 5 getent passwd 2>/dev/null | awk -F: '$3 >= 1000 && $3 < 4000000000 { print $1 }'
}

# Mail addresses, accounts, passwords and keys, what follows the name of a server in an address, homes, and people. The page does the same (cleaner in backend/support.py).
clean() {
  tr -d '\000-\010\013-\037\177' | awk '
    names { if (length($0) > 2 && $0 != "root" && $0 != "nobody") person[$0] = 1; next }
    # Hides whatever looks like this. Its beginning stays, as far as "first" goes.
    function hide(line, look, first,   out, found) {
      out = ""
      while (match(tolower(line), look)) {
        found = substr(line, RSTART, RLENGTH); out = out substr(line, 1, RSTART - 1); line = substr(line, RSTART + RLENGTH)
        match(tolower(found), first); out = out substr(found, 1, RLENGTH) "(...)"
      }
      return out line
    }
    {
      key = "(authorization: *([a-z]+ +)?|bearer +|(password|passwd|pwd|secret|token|api[_-]?key|community) *= *)"
      home = "/(home[a-z0-9_-]*|users?|people)/"
      rest = hide($0, "https?://([^/ ]+@)?[^/ \"\047)]+/[^ \"\047)]+", "^https?://[^/]*/")
      gsub(/:\/\/[^\/ ]+@/, "://(...)@", rest)
      rest = hide(rest, key "[^ \"\047,;&(][^ \"\047,;&]*", "^" key)
      gsub(/[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/, "(...)", rest)
      out = ""
      while (match(rest, /[A-Za-z0-9._%+-]+@[A-Za-z0-9]/)) {
        # An account in front of a server. What Lustre writes so (10.0.0.1@o2ib) is the address of one.
        word = substr(rest, RSTART, RLENGTH - 2)
        out = out substr(rest, 1, RSTART - 1) (word ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ ? word : "(...)") "@"; rest = substr(rest, RSTART + RLENGTH - 1)
      }
      rest = hide(out rest, home "[^/ \"\047:]+", "^" home); out = ""
      while (match(rest, /[A-Za-z0-9_.-]+/)) {
        word = substr(rest, RSTART, RLENGTH); bare = word; sub(/\.+$/, "", bare)
        out = out substr(rest, 1, RSTART - 1) (bare in person ? "(...)" substr(word, length(bare) + 1) : word); rest = substr(rest, RSTART + RLENGTH)
      }
      print out rest
    }' names=1 <(people | sort -u) names= -
}

everything() {
  local name port unit docker=""
  echo "D-aquila support file, $(date '+%Y-%m-%d %H:%M %Z')"
  echo
  echo "The names and addresses of servers are in this file. Passwords, account names, mail addresses and the logs of servers are left out. Read it, and delete what you do not want to pass on."
  echo "이 파일에는 서버의 이름과 주소가 들어 있습니다. 비밀번호, 계정 이름, 메일 주소, 서버의 로그는 넣지 않았습니다. 읽어 보고, 넘기고 싶지 않은 것은 지운 뒤 보내세요."

  part "D-aquila"
  echo "installed: $(head -n 1 "$INSTALL_DIR/VERSION" 2>/dev/null || echo "nothing in $INSTALL_DIR")"
  echo "this folder: $(git -C "$REPO_ROOT" log -1 --format='%cd %h' --date=short 2>/dev/null || grep -v Format "$REPO_ROOT/VERSION" 2>/dev/null || echo unknown)"

  part "Server"
  hostname
  sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | tr -d '"'
  uname -rm
  uptime
  free -h 2>/dev/null
  echo "SELinux: $(getenforce 2>/dev/null || echo none)"
  # Only the name of the firewall: its rules are the business of this server.
  for name in firewalld ufw nftables; do echo "$name: $(systemctl is-active "$name" 2>/dev/null || true)"; done

  part "Docker"
  # When Docker hangs, one question is enough to know it.
  if timeout -k 2 8 docker version --format 'server {{.Server.Version}}, client {{.Client.Version}}' 2>&1; then
    docker="yes"
    ask docker compose version
    ask docker ps -a --filter name=d-aquila --format '{{.Names}}: {{.Status}} ({{.Image}})'
    for name in d-aquila d-aquila-prometheus; do
      ask docker inspect -f '{{.Name}}: exit code {{.State.ExitCode}}, out of memory {{.State.OOMKilled}}, started again {{.RestartCount}} times {{.State.Error}}' "$name"
    done
  else
    echo "Docker is not there, or gives no answer: $(systemctl is-active docker 2>/dev/null || true)"
  fi

  part "Ports"
  for port in $(printf '%s\n' 8000 8443 9090 "$(setting D_AQUILA_TLS_PORT)" "$(setting D_AQUILA_PROMETHEUS_PORT)" | sort -un); do
    echo "$port: $(ss -ltnpH "sport = :$port" 2>/dev/null | awk '{ print $4, $6 }' | tr '\n' ' ' | grep . || echo "nobody listens")"
  done
  echo "D-aquila answers: $(curl -ksS -L --noproxy '*' -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health 2>&1)"
  echo "Prometheus answers: $(curl -sS --noproxy '*' -m 10 -o /dev/null -w '%{http_code}' "$(setting D_AQUILA_PROMETHEUS_URL)/-/ready" 2>&1)"

  part "Slurm"
  if command -v sinfo >/dev/null 2>&1; then ask sinfo --version; else echo "no sinfo on this server"; fi
  for name in /etc/slurm /etc/slurm-llnl /run/munge/munge.socket.2; do [ ! -e "$name" ] || echo "$name is there"; done

  part "Disks"
  ask df -hP "$INSTALL_DIR" /var/lib/docker
  # Names and sizes only. The settings and the lists have people in them.
  ask ls -lhn "$INSTALL_DIR/generated" | awk 'NF > 8 { print $1, $5, $6, $7, $8, $9 }'

  part "Timers"
  for unit in d-aquila-disks d-aquila-copy; do
    echo "$unit: $(systemctl is-active "$unit.timer" 2>/dev/null || true), last run $(systemctl show -p Result --value "$unit.service" 2>/dev/null || true)"
  done
  # D-aquila can write in that folder, so root goes where no link leads and waits for nobody there.
  timeout -k 2 8 dd if="$INSTALL_DIR/generated/copy-away.json" iflag=nofollow,nonblock bs=2000 count=1 2>/dev/null

  part "Settings"
  settings

  [ -n "$docker" ] || return 0
  part "Log of D-aquila"
  # Not who opened which page.
  ask docker logs --tail 3000 d-aquila | grep -Ev '"[A-Z]+ [^"]* HTTP/' | tail -n 200

  part "Log of Prometheus"
  ask docker logs --tail 40 d-aquila-prometheus
}

[ "$(id -u)" -eq 0 ] || { echo "Run it with sudo: sudo bash scripts/install.sh --support / sudo를 붙여 실행하세요." >&2; exit 1; }
FILE="$PWD/d-aquila-support-$(date +%Y%m%d-%H%M%S).txt"
umask 077
set -o noclobber  # Never into a file that is there already, and never where a link of somebody else leads to.
echo "Collecting. This takes a minute at most. / 모으고 있습니다. 길어도 1분쯤 걸립니다."
if ! everything 2>&1 | clean > "$FILE"; then
  echo "The file could not be written: $FILE / 파일을 쓰지 못했습니다. 쓸 수 있는 폴더에서 다시 실행하세요." >&2
  exit 1
fi
# Whoever typed sudo wants to read it.
[ -z "${SUDO_UID:-}" ] || chown -h "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$FILE" 2>/dev/null || true
echo "Made: $FILE"
echo "Read it before you pass it on. The names and addresses of servers are in it, passwords and account names are not. Nothing was sent anywhere."
echo "넘기기 전에 읽어 보세요. 서버의 이름과 주소가 들어 있고, 비밀번호와 계정 이름은 없습니다. 아무 데도 보내지 않았습니다."
