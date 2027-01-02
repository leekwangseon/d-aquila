#!/usr/bin/env bash
set -euo pipefail

APP_NAME="D-aquila"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
GENERATED_DIR="${D_AQUILA_GENERATED_DIR:-$REPO_ROOT/generated}"
FILE_SD_DIR="$GENERATED_DIR/prometheus/file_sd"
REPORT_DIR="$GENERATED_DIR/exporters"
# D-aquila can write in generated/ itself. Whoever gets into it must not get to the other servers from there, so what goes to them lies where only
# root comes. install.sh keeps other things in the same folder.
ROOT_ONLY="${D_AQUILA_ROOT_DIR:-$(dirname "$GENERATED_DIR")-root}"
SCRIPTS_DIR="$ROOT_ONLY/exporters/scripts"
MODE="${1:-${D_AQUILA_EXPORTER_MODE:-plan}}"
SERVERS=("${@:2}")
SSH_USER="${D_AQUILA_EXPORTER_SSH_USER:-root}"
# Twenty of them may run at once, so none may ask for a password. Of two that say something else the first one counts.
SSH_OPTS="-o BatchMode=yes ${D_AQUILA_EXPORTER_SSH_OPTS:--o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new} -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
AT_ONCE="${D_AQUILA_EXPORTER_AT_ONCE:-20}"
case "$AT_ONCE" in ""|0|*[!0-9]*) AT_ONCE=20 ;; esac
# A server where the login hangs, for example because its file storage is away, must not hold up the others. So many seconds are for a login, for
# an installation, and for one that has to fetch an image.
LOOK_SECONDS="${D_AQUILA_EXPORTER_LOGIN_SECONDS:-40}"
INSTALL_SECONDS="${D_AQUILA_EXPORTER_SECONDS:-300}"
IMAGE_SECONDS="${D_AQUILA_EXPORTER_IMAGE_SECONDS:-1200}"
MOST_SERVERS=2000
NODE_EXPORTER_VERSION="${D_AQUILA_NODE_EXPORTER_VERSION:-1.8.2}"
# Another port than usual is said once, to the installer. Every later run has to go by it, or nobody would answer any more. It stands in the
# settings, or after an older version only in the list. There the nodes of the last run have it, and what somebody added may have another one.
port_of() {
  local port
  port="$(sed -n "s/^$1=//p" "${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}/.env" 2>/dev/null | tr -d "\"'" | tail -n 1 || true)"
  [ -n "$port" ] || port="$(sed -n 's/^ *\("instance": \)\{0,1\}"\([^"]*:[0-9][0-9]*\)",\{0,1\}$/\2/p' "$FILE_SD_DIR/$2.json" 2>/dev/null |
    awk -F: 'NR == FNR { node[tolower($1)]; next } tolower($1) in node { count[$2]++ } END { for (port in count) print count[port], port }' "$REPORT_DIR/$4" - 2>/dev/null | sort -k 1,1nr -k 2,2n | sed -n '1s/.* //p' || true)"
  [ -n "$port" ] || port="$(sed -n 's/^ *"[^"]*:\([0-9][0-9]*\)",\{0,1\}$/\1/p' "$FILE_SD_DIR/$2.json" 2>/dev/null | sort -u || true)"
  case "$port" in ""|*[!0-9]*) port="$3" ;; esac
  printf '%s' "$port"
}
NODE_EXPORTER_PORT="${D_AQUILA_NODE_EXPORTER_PORT:-$(port_of D_AQUILA_NODE_EXPORTER_PORT node-exporter 9100 all-nodes.txt)}"
DCGM_EXPORTER_PORT="${D_AQUILA_DCGM_EXPORTER_PORT:-$(port_of D_AQUILA_DCGM_EXPORTER_PORT dcgm-exporter 9400 gpu-nodes.txt)}"
DCGM_EXPORTER_IMAGE="${D_AQUILA_DCGM_EXPORTER_IMAGE:-nvcr.io/nvidia/k8s/dcgm-exporter:3.3.8-3.6.0-ubuntu22.04}"
OPEN_FIREWALL="${D_AQUILA_OPEN_FIREWALL:-true}"
# What the installer was told once counts for every server, also for one that is added later.
WATCH_DISKS="${D_AQUILA_WATCH_DISKS:-$(sed -n 's/^D_AQUILA_WATCH_DISKS=//p' "${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}/.env" 2>/dev/null | tr -d "\"'" | tail -n 1 || true)}"
case "${WATCH_DISKS,,}" in ""|1|true|yes|on) WATCH_DISKS="true" ;; *) WATCH_DISKS="false" ;; esac

# sudo looks in fewer places. Slurm built from source is usually in one of these.
export PATH="$PATH:/usr/local/bin:/opt/slurm/bin"

log() {
  printf '[%s] %s\n' "$APP_NAME" "$*"
}

# What an administrator should know or do: in English, in Korean, then commands to copy.
note() {
  log "NOTE: $1"
  log "참고: $2"
  shift 2
  local line
  for line in "$@"; do
    log "      $line"
  done
}

die() {
  printf '[%s] ERROR: %s\n' "$APP_NAME" "$*" >&2
  exit 1
}

# Goes into a folder of generated/. D-aquila can write there itself and could have left a link in its place, and root must not end up where that leads.
enter() {
  local base
  mkdir -p "$GENERATED_DIR/$1"
  base="$(cd "$GENERATED_DIR" && pwd -P)"
  cd "$base/$1" && [ "$(pwd -P)" = "$base/$1" ] ||
    die "$GENERATED_DIR/$1 leads to another place. Remove it, then run this again. / $GENERATED_DIR/$1 이 다른 곳을 가리킵니다. 지운 뒤 다시 실행하세요."
}

# Puts files that were made elsewhere into such a folder. What lies there under the same name is taken away and never written to, and nobody reads
# half a file.
publish() {
  local folder="$1" file name
  shift
  (
    enter "$folder"
    for file in "$@"; do
      name="${file##*/}"
      cp --remove-destination --preserve=mode "$file" "./.$name.new"
      mv -fT "./.$name.new" "./$name"
    done
  )
}

# What another server wrote, without what would move the cursor of this terminal or change its colours.
plain() {
  tr -d '\000-\010\013-\037\177'
}

usage() {
  cat <<EOF
Usage: scripts/setup-exporters.sh [plan|generate-scripts|deploy|disks]
       scripts/setup-exporters.sh deploy SERVER...
       scripts/setup-exporters.sh deploy --again

Modes:
  plan              Detect nodes and generate reports/file_sd targets only.
  generate-scripts  Generate reports, file_sd targets, and reusable installer scripts.
  deploy            Generate everything and SSH deploy exporters to detected nodes.
  deploy SERVER...  Install them on these servers only, for example on those of the storage: deploy mds01 oss01 oss02
                    이름을 적은 서버에만 설치합니다. 다른 서버와 수집 목록은 바꾸지 않습니다.
                    Many of them at once / 여러 대를 한 번에: deploy 'gpu[01-20]' nas1
  deploy --again    Once more on those servers where the last "deploy" did not work.
                    지난번에 설치하지 못한 서버에만 다시 설치합니다.
  disks             Only watch the disks and the services of the server on which this runs. The installer does that by itself.

With node_exporter come two small programs that look at the server once a minute: at its disks (scripts/disk-states.py), and at its
services, its folders and its last start (scripts/server-states.py). So D-aquila can show which disk is broken and what stopped. They
only read. To leave both away, set D_AQUILA_WATCH_DISKS=false.
node_exporter와 함께, 1분마다 디스크와 서비스의 상태를 읽는 작은 프로그램 두 개가 들어갑니다. 읽기만 합니다.

A server with a firewall (firewalld or ufw) lets this one in, and nobody else. To leave the firewalls alone, set
D_AQUILA_OPEN_FIREWALL=false.

Environment:
  D_AQUILA_EXPORTER_SSH_USER=root
  D_AQUILA_EXPORTER_AT_ONCE=20       So many servers at the same time.
  D_AQUILA_EXPORTER_SECONDS=300      So long one server may take. The others do not wait for it.
  D_AQUILA_NODE_EXPORTER_VERSION=$NODE_EXPORTER_VERSION
  D_AQUILA_DCGM_EXPORTER_IMAGE=$DCGM_EXPORTER_IMAGE
EOF
}

# Whether this is the name of a server and nothing else. It becomes a part of commands, so one that comes out of a file or from Slurm is looked at
# as well as one that somebody typed.
is_name() {
  local LC_ALL=C
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
}

# "gpu[01-03,07],nas1" -> gpu01 gpu02 gpu03 gpu07 nas1, added to SERVERS.
add_servers() {
  local word="$1" before inside after piece pieces number last width name
  while [[ "$word" =~ ^(([^],[]|\[[^]]*\])+),(.*)$ ]]; do
    word="${BASH_REMATCH[3]}"
    add_servers "${BASH_REMATCH[1]}"
  done
  if [[ "$word" =~ ^([^][]*)\[([0-9,-]+)\](.*)$ ]]; then
    before="${BASH_REMATCH[1]}" inside="${BASH_REMATCH[2]}" after="${BASH_REMATCH[3]}"
    IFS=, read -r -a pieces <<< "$inside"
    for piece in "${pieces[@]}"; do
      [[ "$piece" =~ ^([0-9]{1,9})(-([0-9]{1,9}))?$ ]] || die "This is no range of servers: $1"
      number=$((10#${BASH_REMATCH[1]})) last=$((10#${BASH_REMATCH[3]:-${BASH_REMATCH[1]}})) width="${#BASH_REMATCH[1]}"
      [ "$number" -le "$last" ] || die "This is no range of servers: $1"
      while [ "$number" -le "$last" ]; do
        printf -v name '%s%0*d%s' "$before" "$width" "$number" "$after"
        add_servers "$name"
        number=$((number + 1))
      done
    done
    return
  fi
  is_name "$word" || die "This is no name of a server: ${word//[![:print:]]/?}"
  SERVERS+=("$word")
  [ "${#SERVERS[@]}" -le "$MOST_SERVERS" ] || die "These are too many servers at once. The most are $MOST_SERVERS. / 한 번에 ${MOST_SERVERS}대까지 설치할 수 있습니다."
}

# The other way round: names, one on a line, become one line that people can read.
folded() {
  sort -V | awk '
    function pad(number, width,  text) { text = number ""; while (length(text) < width) text = "0" text; return text }
    function run() { groups = groups (groups == "" ? "" : ",") (from == to ? from : from "-" to) }
    function finish() {
      if (group == "") return
      run(); line = line (line == "" ? "" : " ") before (groups ~ /[-,]/ ? "[" groups "]" : groups) after; group = ""
    }
    {
      host = $0; rest = ""
      if ((dot = index(host, ".")) > 0) { rest = substr(host, dot); host = substr(host, 1, dot - 1) }
      if (!match(host, /[0-9]+[^0-9]*$/)) { finish(); line = line (line == "" ? "" : " ") $0; next }
      front = substr(host, 1, RSTART - 1); digits = substr(host, RSTART); tail = digits
      sub(/[^0-9]+$/, "", digits); tail = substr(tail, length(digits) + 1) rest
      if (group == front "/" tail && digits == pad(to + 1, length(from))) { to = digits; next }
      if (group == front "/" tail) run()
      else { finish(); group = front "/" tail; before = front; after = tail; groups = "" }
      from = to = digits
    }
    END { finish(); print line }'
}

names_of() {
  printf '%s\n' "$@" | folded
}

normalize_mode() {
  local words=(${SERVERS[@]+"${SERVERS[@]}"}) word
  case "$MODE" in
    --plan|plan) MODE="plan" ;;
    --generate-scripts|generate-scripts|scripts) MODE="generate-scripts" ;;
    --deploy|deploy) MODE="deploy" ;;
    --disks|disks) MODE="disks" ;;
    on-one) return ;;  # One step on one server. "deploy" calls this script for each of them.
    -h|--help|help) usage; exit 0 ;;
    *) die "Unknown exporter setup mode: $MODE" ;;
  esac
  [ "${#words[@]}" -eq 0 ] || [ "$MODE" = "deploy" ] || die "Only \"deploy\" takes names of servers: ${words[*]}"
  SERVERS=()
  if [ "${words[*]-}" = "--again" ]; then
    [ -e "$REPORT_DIR/deploy-results.txt" ] || die "There is no list of the last time. Run \"deploy\" first. / 지난번 기록이 없습니다. 먼저 deploy를 실행하세요."
    mapfile -t words < <(awk '$3 != "OK" { print $2 }' "$REPORT_DIR/deploy-results.txt" | sort -u)
    if [ "${#words[@]}" -eq 0 ]; then
      log "The last time everything worked on every server. / 지난번에 모든 서버에 설치되었습니다."
      exit 0
    fi
  fi
  for word in ${words[@]+"${words[@]}"}; do
    add_servers "$word"
  done
}

is_here() {
  [ "$1" = "localhost" ] || [ "$1" = "$(uname -n)" ] || [ "$1" = "$(uname -n | cut -d. -f1)" ]
}

# Run a command on a server. It reads what this function reads.
feed() {
  if is_here "$1"; then
    # Where the administrator logged in from is nobody's business here.
    env -u SSH_CONNECTION bash -c "$2"
  else
    ssh $SSH_OPTS "${SSH_USER}@$1" "$2"
  fi
}

remote() {
  feed "$1" "$2" < /dev/null
}

# A folder in the one of root, which is closed to everybody else.
own_folder() {
  mkdir -p "$ROOT_ONLY"
  chmod 700 "$ROOT_ONLY"
  mkdir -p "$1"
}

BASE="/opt/d-aquila-exporters/node-exporter"
LISTS_STAY=""
# The lists and the reports of this run are made in $MADE, go by from there, and are put into generated/ for people to read.
detect_nodes() {
  local raw="$MADE/scontrol-nodes.txt"
  : > "$MADE/all-nodes.txt"
  : > "$MADE/gpu-nodes.txt"
  : > "$MADE/cpu-nodes.txt"

  if command -v scontrol >/dev/null 2>&1; then
    scontrol show node -o > "$raw" || true
  else
    : > "$raw"
  fi

  if [ ! -s "$raw" ]; then
    # Slurm can be away for a while, for example for an update of its own. Its nodes are still there, and somebody has to go on watching them.
    if command -v scontrol >/dev/null 2>&1 && grep -q ':[0-9]' "$FILE_SD_DIR/node-exporter.json" 2>/dev/null; then
      LISTS_STAY="true"
      log "Slurm does not answer. The servers that are watched already stay on the lists."
    else
      log "Slurm nodes were not detected. Falling back to standalone localhost mode."
    fi
    printf 'localhost\n' > "$MADE/all-nodes.txt"
    printf 'localhost\n' > "$MADE/cpu-nodes.txt"
    publish exporters "$MADE"/*-nodes.txt
    return
  fi

  while IFS= read -r line; do
    local node gpu_total gres cfg_tres
    # Only at the beginning. Further on stand the notes of people, who can write anything there.
    node="$(printf '%s\n' "$line" | sed -n 's/^ *NodeName=\([^ ]*\).*/\1/p')"
    gres="$(printf '%s\n' "$line" | sed -n 's/.*Gres=\([^ ]*\).*/\1/p')"
    cfg_tres="$(printf '%s\n' "$line" | sed -n 's/.*CfgTRES=\([^ ]*\).*/\1/p')"
    [ -n "$node" ] || continue
    if ! is_name "$node"; then
      log "Slurm has a node whose name cannot be the name of a server, and it is left out: ${node//[![:print:]]/?}"
      continue
    fi
    printf '%s\n' "$node" >> "$MADE/all-nodes.txt"
    gpu_total=0
    if printf '%s %s\n' "$gres" "$cfg_tres" | grep -Eq 'gpu(:|=|/gpu=)[^, ]*[0-9]|gres/gpu=[1-9]'; then
      gpu_total=1
    fi
    if [ "$gpu_total" -eq 1 ]; then
      printf '%s\n' "$node" >> "$MADE/gpu-nodes.txt"
    else
      printf '%s\n' "$node" >> "$MADE/cpu-nodes.txt"
    fi
  done < "$raw"

  sort -u -o "$MADE/all-nodes.txt" "$MADE/all-nodes.txt"
  sort -u -o "$MADE/gpu-nodes.txt" "$MADE/gpu-nodes.txt"
  sort -u -o "$MADE/cpu-nodes.txt" "$MADE/cpu-nodes.txt"
  publish exporters "$MADE"/*-nodes.txt
}

json_targets() {
  local input="$1"
  local port="$2"
  local label="$3"
  local output="$4"
  {
    printf '[\n'
    printf '  {\n'
    printf '    "labels": {"job": "%s"},\n' "$label"
    printf '    "targets": [\n'
    local first=1
    while IFS= read -r node; do
      [ -n "$node" ] || continue
      if [ "$first" -eq 0 ]; then
        printf ',\n'
      fi
      first=0
      printf '      "%s:%s"' "$node" "$port"
    done < "$input"
    printf '\n    ]\n'
    printf '  }\n'
    printf ']\n'
  } > "$output"
}

# How to put the exporter into the image that nodes start from.
image_commands() {
  local word=image
  if command -v wwctl >/dev/null 2>&1; then
    # Warewulf before 4.6 calls its images containers.
    wwctl image --help >/dev/null 2>&1 || word=container
    echo "sudo wwctl $word exec --bind $SCRIPTS_DIR:/mnt IMAGE /bin/bash /mnt/install-node-exporter-remote.sh"
    echo "(IMAGE: a name that \"wwctl $word list\" shows)"
  else
    echo "Run $SCRIPTS_DIR/install-node-exporter-remote.sh inside the image, for example with chroot."
  fi
}

write_plan() {
  local total cpu gpu list
  for list in node-exporter dcgm-exporter ipmi-exporter; do
    # One that only root can read was made by an older version of this script. Where the list stays, it is made anew for all to read.
    [ -n "$(find "$FILE_SD_DIR/$list.json" -maxdepth 0 -type f ! -perm -a+r 2>/dev/null || true)" ] || continue
    dd if="$FILE_SD_DIR/$list.json" iflag=nofollow,nonblock 2>/dev/null > "$DEPLOY_WORK/.list" && mv "$DEPLOY_WORK/.list" "$MADE/$list.json" || true
  done
  if [ -z "$LISTS_STAY" ]; then
    json_targets "$MADE/all-nodes.txt" "$NODE_EXPORTER_PORT" "node-exporter" "$MADE/node-exporter.json"
    json_targets "$MADE/gpu-nodes.txt" "$DCGM_EXPORTER_PORT" "dcgm-exporter" "$MADE/dcgm-exporter.json"
  fi
  [ -f "$FILE_SD_DIR/ipmi-exporter.json" ] || printf '[]\n' > "$MADE/ipmi-exporter.json"
  # Prometheus runs as another user than root, and has to read them also where new files are for root alone.
  (enter prometheus/file_sd && chmod a+rx .)
  for list in "$MADE"/*.json; do
    [ ! -e "$list" ] || { chmod a+r "$list" && publish prometheus/file_sd "$list"; }
  done

  total="$(wc -l < "$MADE/all-nodes.txt" | tr -d ' ')"
  cpu="$(wc -l < "$MADE/cpu-nodes.txt" | tr -d ' ')"
  gpu="$(wc -l < "$MADE/gpu-nodes.txt" | tr -d ' ')"

  cat > "$MADE/install-report.txt" <<EOF
D-aquila exporter setup plan

Nodes:
  Total: $total
  CPU-only nodes: $cpu
  GPU nodes: $gpu

Exporter targets:
  node-exporter: $total nodes, port $NODE_EXPORTER_PORT
  dcgm-exporter: $gpu GPU nodes, port $DCGM_EXPORTER_PORT
  ipmi-exporter: not configured by default

Generated Prometheus file_sd:
  $FILE_SD_DIR/node-exporter.json
  $FILE_SD_DIR/dcgm-exporter.json
  $FILE_SD_DIR/ipmi-exporter.json

Nodes that start from an image (no disk):
  An exporter installed by "deploy" is gone after the next start of such a node. Put it into the image:
$(image_commands | sed 's/^/    /')
  The DCGM exporter needs the GPU while it is installed. Run "deploy" again after GPU nodes restarted.
EOF

  cat > "$DEPLOY_WORK/exporter-plan.json" <<EOF
{
  "node_exporter": {
    "port": $NODE_EXPORTER_PORT,
    "nodes_file": "$REPORT_DIR/all-nodes.txt"
  },
  "dcgm_exporter": {
    "port": $DCGM_EXPORTER_PORT,
    "nodes_file": "$REPORT_DIR/gpu-nodes.txt",
    "image": "$DCGM_EXPORTER_IMAGE"
  },
  "prometheus_file_sd": "$FILE_SD_DIR"
}
EOF
  publish exporters "$MADE/install-report.txt" "$DEPLOY_WORK/exporter-plan.json"

  log "Exporter plan generated."
  log "Report: $REPORT_DIR/install-report.txt"
}

# What both scripts do about a firewall on the server where they run.
OPEN_PORT="$(cat <<'EOF'
# The server that installs this collects the numbers. A firewall lets that one in, and nobody else.
open_port() {
  local from here card zone rule
  read -r from _ here _ <<< "${SSH_CONNECTION:-}"
  [ -n "$from" ] && [ "${D_AQUILA_OPEN_FIREWALL:-}" = "true" ] || return 0
  if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    card="$(ip -o addr show | awk -v here="$here" '{ split($4, part, "/") } part[1] == here && !seen++ { print $2 }')"
    zone="$(firewall-cmd --get-zone-of-interface="$card" 2>/dev/null || firewall-cmd --get-default-zone)"
    rule="rule family=\"$([[ "$from" == *:* ]] && echo ipv6 || echo ipv4)\" source address=\"$from\" port port=\"$PORT\" protocol=\"tcp\" accept"
    if [ "$(firewall-cmd --permanent --zone="$zone" --get-target 2>/dev/null)" = "ACCEPT" ] || firewall-cmd --zone="$zone" --query-port="$PORT/tcp" >/dev/null 2>&1 ||
      firewall-cmd --zone="$zone" --query-rich-rule="$rule" >/dev/null 2>&1; then
      return 0
    fi
    # Both at once, because reading the files again would drop what others opened without saving it.
    firewall-cmd --permanent --zone="$zone" --add-rich-rule="$rule" >/dev/null && firewall-cmd --zone="$zone" --add-rich-rule="$rule" >/dev/null || return 0
    echo "The firewall (firewalld, zone $zone) lets $from in on port $PORT now."
  elif LC_ALL=C ufw status 2>/dev/null | grep "Status: active" >/dev/null; then
    ufw allow proto tcp from "$from" to any port "$PORT" >/dev/null || return 0
    echo "The firewall (ufw) lets $from in on port $PORT now."
  fi
}
EOF
)"

# What a script does about the disks of the server where it runs. The program comes along in the script, because
# nodes often reach nothing but this server.
disks_part() {
  cat <<'EOF'

# Whether the server itself runs a program, and none of the people who work there. All four numbers count: a program that lends its user the rights
# of root still says who that is. systemd makes up an account of its own for a service that wants one.
of_the_server() {
  local id ids
  read -r -a ids <<< "$(sed -n 's/^Uid://p' "/proc/$1/status" 2>/dev/null)"
  [ "${#ids[@]}" -gt 0 ] || return 1
  for id in "${ids[@]}"; do
    [ "$id" -lt 1000 ] || [ "$id" -eq 65534 ] || [ -e "/run/systemd/dynamic-uid/$id" ] || return 1
  done
}

# Where a node_exporter that somebody else installed looks for the numbers of other programs. Empty: nowhere. Root writes there from now on, so
# nobody can name a place by giving a program of their own the same name.
textfile_folder() {
  local process folder=""
  for process in $(pgrep 'node_exporter|prometheus-node' 2>/dev/null || true); do
    of_the_server "$process" || continue
    folder="$(tr '\0' '\n' < "/proc/$process/cmdline" 2>/dev/null | sed -n 's/^--*collector\.textfile\.directory=//p' | tail -n 1)"
    [[ "$folder" =~ ^/[A-Za-z0-9._/-]+$ && "$folder/" != */../* ]] || folder=""
    [ -z "$folder" ] || break
  done
  # The packages of Debian and Ubuntu look there without being told.
  if [ -z "$folder" ] && [ -d /var/lib/prometheus/node-exporter ]; then folder=/var/lib/prometheus/node-exporter; fi
  echo "$folder"
}

# An earlier run may have added the timer. What it wrote last goes with it, or it would look like news that stay away.
leave_disks() {
  local units=/etc/systemd/system name wrote
  [ -e "$units/d-aquila-disks.timer" ] || return 0
  systemctl disable --now d-aquila-disks.timer >/dev/null 2>&1 || true
  for name in d-aquila-look d-aquila-disks d-aquila-states d-aquila-fabric; do
    [ -e "$units/$name.service" ] || continue
    wrote="$(sed -n 's/^ExecStart=.* --out "\{0,1\}\([^ "]*\)"\{0,1\}\( .*\)\{0,1\}$/\1/p' "$units/$name.service" 2>/dev/null || true)"
    systemctl stop "$name.service" >/dev/null 2>&1 || true
    [ -z "$wrote" ] || rm -f "$wrote"
  done
  echo "The disks of this server are not watched any more, and neither are its services and folders."
}

# Once a minute a timer writes down how the disks are and what goes on inside the server, and node_exporter passes it on. It only reads.
watch_disks() {
  local folder="$1" python own="${D_AQUILA_OWN_SERVER:-}" programs=/opt/d-aquila-exporters
  if [ "${D_AQUILA_WATCH_DISKS:-true}" != "true" ]; then
    leave_disks
    return 0
  fi
  # Rocky 8 keeps its Python in a place of its own.
  python="$(command -v python3 || ls /usr/libexec/platform-python 2>/dev/null || true)"
  if [ -z "$python" ]; then
    echo "The disks of this server are not watched, because it has no Python 3."
    return 0
  fi
  if [ -z "$folder" ]; then
    echo "The disks of this server are not watched. Start its node_exporter with --collector.textfile.directory=/var/lib/d-aquila/metrics and run this again."
    return 0
  fi
  mkdir -p "$programs" "$folder" /var/lib/d-aquila
  cat > "$programs/disk-states.py" <<'D_AQUILA_DISK_STATES'
EOF
  cat "$SCRIPT_DIR/disk-states.py"
  cat <<'EOF'
D_AQUILA_DISK_STATES
  cat > "$programs/server-states.py" <<'D_AQUILA_SERVER_STATES'
EOF
  cat "$SCRIPT_DIR/server-states.py"
  cat <<'EOF'
D_AQUILA_SERVER_STATES
  cat > "$programs/fabric-links.py" <<'D_AQUILA_FABRIC_LINKS'
EOF
  cat "$SCRIPT_DIR/fabric-links.py"
  cat <<'EOF'
D_AQUILA_FABRIC_LINKS
  # The timer waits until what it started has ended, and a disk that hangs can take minutes. So it starts something that ends at once and
  # brings the others along. None waits for another: a disk that hangs must not silence the rest.
  cat > /etc/systemd/system/d-aquila-look.service <<SERVICE
[Unit]
Description=D-aquila: once a minute
Wants=d-aquila-disks.service d-aquila-states.service d-aquila-fabric.service

[Service]
Type=oneshot
ExecStart=/bin/true
SERVICE
  cat > /etc/systemd/system/d-aquila-disks.service <<SERVICE
[Unit]
Description=D-aquila: how the disks of this server are

[Service]
Type=oneshot
ExecStart=$python -I $programs/disk-states.py --out "$folder/d-aquila-disks.prom" --memory /var/lib/d-aquila/disks.json
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=120
SERVICE
  cat > /etc/systemd/system/d-aquila-states.service <<SERVICE
[Unit]
Description=D-aquila: what goes on inside this server

[Service]
Type=oneshot
ExecStart=$python -I $programs/server-states.py --out "$folder/d-aquila-states.prom" --memory /run/d-aquila-states.json
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=60
SERVICE
  # Somebody may install the programs of this server again like those of any other. It stays the one that always asks.
  ! grep -q '^ExecStart=.* --always$' /etc/systemd/system/d-aquila-fabric.service 2>/dev/null || own=true
  cat > /etc/systemd/system/d-aquila-fabric.service <<SERVICE
[Unit]
Description=D-aquila: how the InfiniBand network is connected

[Service]
Type=oneshot
ExecStart=$python -I $programs/fabric-links.py --out "$folder/d-aquila-fabric.prom"${own:+ --always}
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=90
SERVICE
  cat > /etc/systemd/system/d-aquila-disks.timer <<TIMER
[Unit]
Description=D-aquila: look at the disks and into the server once a minute

[Timer]
Unit=d-aquila-look.service
OnActiveSec=1
OnUnitActiveSec=60
AccuracySec=5

[Install]
WantedBy=timers.target
TIMER
  if [ -d /run/systemd/system ]; then
    systemctl daemon-reload
    systemctl enable d-aquila-disks.timer
    systemctl restart d-aquila-disks.timer
  else
    systemctl enable d-aquila-disks.timer
  fi
}
EOF
}

write_generated_scripts() {
  own_folder "$SCRIPTS_DIR"
  cat - <(printf '%s\n' "$OPEN_PORT") <(disks_part) > "$SCRIPTS_DIR/install-node-exporter-remote.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
VERSION="${NODE_EXPORTER_VERSION:-1.8.2}"
PORT="${NODE_EXPORTER_PORT:-9100}"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) ARCH="amd64" ;;
  aarch64|arm64) ARCH="arm64" ;;
  *) echo "Unsupported architecture: $ARCH" >&2; exit 1 ;;
esac
BASE="/opt/d-aquila-exporters/node-exporter"
URL="https://github.com/prometheus/node_exporter/releases/download/v${VERSION}/node_exporter-${VERSION}.linux-${ARCH}.tar.gz"

EOF
  cat >> "$SCRIPTS_DIR/install-node-exporter-remote.sh" <<'EOF'

# Somebody may have installed one for another Prometheus. It serves both, and a second one would find the port taken.
if [ -d /run/systemd/system ] && [ ! -e /etc/systemd/system/node-exporter.service ] && curl -fsS --noproxy '*' --max-time 3 "http://127.0.0.1:$PORT/metrics" 2>/dev/null | grep '^node_exporter_build_info' >/dev/null; then
  echo "A node_exporter answers on port $PORT already. It stays as it is."
  open_port
  watch_disks "$(textfile_folder)"
  exit 0
fi

mkdir -p "$BASE"
cd "$BASE"
if ! ./node_exporter --version 2>&1 | grep -F "version $VERSION " >/dev/null; then
  # The server that installs this usually brought the archive along.
  if [ ! -s "node_exporter-$VERSION.tgz" ]; then
    curl -fsSL --connect-timeout 10 --max-time 300 "$URL" -o archive.part
    mv archive.part "node_exporter-$VERSION.tgz"
  fi
  tar -xzf "node_exporter-$VERSION.tgz" --strip-components=1 --no-same-owner
  rm -f node_exporter*.tgz
fi
METRICS=/var/lib/d-aquila/metrics
mkdir -p "$METRICS"
cat > /etc/systemd/system/node-exporter.service <<SERVICE
[Unit]
Description=D-aquila node-exporter
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$BASE/node_exporter --web.listen-address=:$PORT --collector.textfile.directory=$METRICS
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
SERVICE
if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable node-exporter
  systemctl restart node-exporter
  open_port
else
  # Inside an image nothing is running. The node starts it when it boots.
  systemctl enable node-exporter
fi
watch_disks "$METRICS"
EOF

  cat - <(printf '%s\n' "$OPEN_PORT") > "$SCRIPTS_DIR/install-dcgm-exporter-remote.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
PORT="${DCGM_EXPORTER_PORT:-9400}"
IMAGE="${DCGM_EXPORTER_IMAGE:-nvcr.io/nvidia/k8s/dcgm-exporter:3.3.8-3.6.0-ubuntu22.04}"

EOF
  cat >> "$SCRIPTS_DIR/install-dcgm-exporter-remote.sh" <<'EOF'

nvidia-smi >/dev/null
if command -v docker >/dev/null 2>&1; then
  docker rm -f dcgm-exporter >/dev/null 2>&1 || true
  docker run -d --name dcgm-exporter --restart unless-stopped --gpus all -p "$PORT:9400" "$IMAGE"
elif command -v podman >/dev/null 2>&1; then
  podman rm -f dcgm-exporter >/dev/null 2>&1 || true
  podman run -d --name dcgm-exporter --restart=always --device nvidia.com/gpu=all -p "$PORT:9400" "$IMAGE"
else
  echo "Docker or Podman is required for automatic dcgm-exporter deployment." >&2
  exit 1
fi
open_port
EOF

  chmod +x "$SCRIPTS_DIR/"*.sh
  log "Generated reusable remote installer scripts in $SCRIPTS_DIR"
}

# What has to be known about a server before anything is done there, in one login: "D-aquila x86_64 has image gpu". Slurm knows which of its nodes
# have a GPU, any other server is asked. A broken card can hold up the answer for minutes.
look_at() {
  local node="$1" ask
  ask='printf "D-aquila %s" "$(uname -m)"
! '"$BASE"'/node_exporter --version 2>&1 | grep -F "version '"$NODE_EXPORTER_VERSION"' " >/dev/null || printf " has"
if [ -e /warewulf ]; then printf " image"; else case "$(findmnt -no FSTYPE /)" in rootfs|ramfs|tmpfs|overlay|squashfs) printf " image" ;; esac; fi'
  if ! grep -qxF "$node" "$MADE/all-nodes.txt" && ! is_here "$node"; then
    ask="$ask"'
! timeout 15 nvidia-smi -L 2>/dev/null | grep GPU >/dev/null || printf " gpu"'
  fi
  remote "$node" "$ask
echo" > "$DEPLOY_WORK/$node"
}

# Whether look_at found this about a server.
found_at() {
  sed -n 's/.*D-aquila //p' "$DEPLOY_WORK/$1" 2>/dev/null | grep -qw -e "$2"
}

arch_of() {
  if found_at "$1" x86_64; then echo amd64; elif found_at "$1" aarch64; then echo arm64; fi
}

archive_for() {
  echo "$ROOT_ONLY/exporters/downloads/node_exporter-$NODE_EXPORTER_VERSION.linux-$1.tar.gz"
}

# Nodes often have no way to the internet. This server loads the program once and passes it on. In a package for servers without
# internet it is there already. Without internet here, the node may still have some.
fetch_node_exporter() {
  local file
  file="$(archive_for "$1")"
  [ ! -s "$file" ] || return 0
  own_folder "${file%/*}"
  curl -fsSL --connect-timeout 10 --max-time 300 "https://github.com/prometheus/node_exporter/releases/download/v$NODE_EXPORTER_VERSION/${file##*/}" -o "$file.part" || return 1
  mv "$file.part" "$file"
}

bring_node_exporter() {
  local node="$1" arch file
  arch="$(arch_of "$node")"
  file="$(archive_for "$arch")"
  [ -n "$arch" ] && ! found_at "$node" has && [ -s "$file" ] || return 0
  feed "$node" "mkdir -p $BASE && cat > $BASE/archive.part && mv $BASE/archive.part $BASE/node_exporter-$NODE_EXPORTER_VERSION.tgz" < "$file" || true
}

deploy_node_exporter() {
  log "Deploying node-exporter to $1"
  bring_node_exporter "$1"
  feed "$1" "NODE_EXPORTER_VERSION='$NODE_EXPORTER_VERSION' NODE_EXPORTER_PORT='$NODE_EXPORTER_PORT' D_AQUILA_OPEN_FIREWALL='$OPEN_FIREWALL' D_AQUILA_WATCH_DISKS='$WATCH_DISKS' bash -s" < "$SCRIPTS_DIR/install-node-exporter-remote.sh"
}

deploy_dcgm_exporter() {
  log "Deploying dcgm-exporter to $1"
  feed "$1" "DCGM_EXPORTER_PORT='$DCGM_EXPORTER_PORT' DCGM_EXPORTER_IMAGE='$DCGM_EXPORTER_IMAGE' D_AQUILA_OPEN_FIREWALL='$OPEN_FIREWALL' bash -s" < "$SCRIPTS_DIR/install-dcgm-exporter-remote.sh"
}

# Prometheus asks from this server. So the last question is whether it gets an answer here. A server with a lot to do needs a while to start the
# exporter. Where a firewall swallows the question every try takes long (28), so there are only half as many.
answers() {
  local left="$3" code
  command -v curl >/dev/null 2>&1 || return 0
  while [ "$left" -gt 0 ]; do
    code=0
    curl -fsS --noproxy '*' --max-time 3 -o /dev/null "http://$1:$2/metrics" 2>/dev/null || code=$?
    [ "$code" -ne 0 ] || return 0
    [ "$code" -ne 28 ] || left=$((left - 1))
    left=$((left - 1))
    sleep "${D_AQUILA_EXPORTER_PAUSE:-2}"
  done
  return 1
}

has_gpu() {
  grep -qxF "$1" "$MADE/gpu-nodes.txt" || found_at "$1" gpu
}

# One step on one server, in a process of its own. How it ends tells how it went.
NO_ANSWER=3
NO_ADDRESS=4
on_one() {
  local step="$1" node="$2"
  case "$step" in
    look)
      # A name server that is away lets every question wait. So this belongs here, where nobody else has to wait for it.
      look_at "$node" || { timeout 5 getent ahosts "$node" >/dev/null 2>&1 || exit "$NO_ADDRESS"; exit 1; }
      ;;
    node)
      deploy_node_exporter "$node" || exit 1
      answers "$node" "$NODE_EXPORTER_PORT" 12 || exit "$NO_ANSWER"
      ;;
    dcgm)
      deploy_dcgm_exporter "$node" || exit 1
      answers "$node" "$DCGM_EXPORTER_PORT" 15 || exit "$NO_ANSWER"
      ;;
  esac
}

# Waits for that process, at most so many seconds, and says how it went.
wait_for_one() {
  local step="$1" seconds="$2" node="$3" child="" code=0 result
  trap '[ -z "$child" ] || kill "$child" 2>/dev/null; exit' TERM
  timeout -k 10 "$seconds" bash "$SCRIPT_DIR/setup-exporters.sh" on-one "$step" "$node" >> "$LOGS/$node.log" 2>&1 < /dev/null &
  child=$!
  wait "$child" || code=$?
  case "$code" in
    0) result="OK" ;;
    124|137) result="TIMEOUT" ;;
    "$NO_ANSWER") result="UNREACHABLE" ;;
    "$NO_ADDRESS") result="NAMELESS" ;;
    *) result="FAILED" ;;
  esac
  echo "$node=$result" >&"$BELL"
}

# One of those that side_by_side started has ended.
one_is_done() {
  local node result line="" piece="" quiet=0
  # Counted and not read from the clock: on a new server that is often put right just now, and then all of them would seem lost.
  # The second can end in the middle of a line. What came of it until then belongs to the rest: "n1=OK" must not become "1=OK".
  until read -r -t 1 -u "$BELL" piece; do
    line+="$piece"
    quiet=$((quiet + 1))
    # None of them can still run after so long. The server had no process left for one of them.
    if [ "$quiet" -gt $((seconds + 60)) ]; then
      running=0
      return 0
    fi
  done
  line+="$piece"
  node="${line%=*}" result="${line##*=}"
  running=$((running - 1)) over=$((over + 1))
  went["$step $node"]="$result"
  if [ "$step" != "look" ] || [ "$result" != "OK" ]; then
    # What the server said last is the reason, except where all went well on it and only the way there is closed.
    log "[$over/$total] $node $result$(case "$result" in OK|UNREACHABLE) ;; *) tail -n 1 "$LOGS/$node.log" | plain | cut -c 1-200 | sed 's/^/: /' ;; esac)"
  fi
}

# One step on many servers, AT_ONCE of them at the same time. What each of them says goes into a file of its own.
side_by_side() {
  local step="$1" seconds="$2" total running=0 over=0 node
  shift 2
  total=$#
  for node in "$@"; do
    [ "$running" -lt "$AT_ONCE" ] || one_is_done
    wait_for_one "$step" "$seconds" "$node" &
    running=$((running + 1))
  done
  while [ "$running" -gt 0 ]; do
    one_is_done
  done
}

# What this run did, and in the list what "--again" goes by. Whoever tries one server by name has not mended the others: their lines stay until all
# nodes are served anew. missing: what is written for a server that nobody has heard of.
write_results() {
  local missing="$1" node list="$REPORT_DIR/deploy-results.txt"
  {
    for node in "${nodes[@]}"; do
      if [ "${went["look $node"]:-$missing}" = "OK" ]; then
        printf 'node-exporter %s %s\n' "$node" "${went["node $node"]:-$missing}"
      else
        printf 'ssh %s %s\n' "$node" "${went["look $node"]:-$missing}"
      fi
    done
    for node in ${gpus[@]+"${gpus[@]}"}; do
      printf 'dcgm-exporter %s %s\n' "$node" "${went["dcgm $node"]:-$missing}"
    done
  } > "$DEPLOY_WORK/.results"
  if [ "${#SERVERS[@]}" -gt 0 ] && [ -e "$list" ]; then
    awk 'NR == FNR { now[$2]; print; next } !($2 in now)' "$DEPLOY_WORK/.results" "$list" | sort -s -k 2,2 > "$MADE/deploy-results.txt"
  else
    cp "$DEPLOY_WORK/.results" "$MADE/deploy-results.txt"
  fi
  publish exporters "$MADE/deploy-results.txt"
  # The logs of the last time go, and those of this one come.
  (enter exporters && rm -rf ./deploy-logs)
  set -- "$LOGS"/*
  [ ! -e "$1" ] || publish exporters/deploy-logs "$@"
}

# The servers of this run where a line ends like this.
with_result() {
  awk -v what="$1" -v result="$2" '$1 ~ what && $3 == result { print $2 }' "$DEPLOY_WORK/.results" | sort -u
}

again_command() {
  echo "cd $REPO_ROOT && sudo bash scripts/setup-exporters.sh deploy --again"
}

# Somebody pressed Ctrl+C, or the terminal is gone. What was started on this server ends with it.
stop_deploying() {
  trap '' INT TERM HUP
  kill $(jobs -p) 2>/dev/null || true
  wait
  write_results STOPPED
  note "stopped. The rest of the servers:" "멈췄습니다. 나머지 서버에 설치하려면:" "$(again_command)"
  exit 130
}

deploy() {
  local node arch kind result count nodes=() ready=() gpus=() forgetful=() unwatched=() hanging locked=() nameless=() unreachable commands
  local -A went=() wanted=()
  write_generated_scripts
  if [ "${#SERVERS[@]}" -gt 0 ]; then
    mapfile -t nodes < <(printf '%s\n' "${SERVERS[@]}" | sort -u)
  else
    mapfile -t nodes < "$MADE/all-nodes.txt"
  fi
  LOGS="$DEPLOY_WORK/.logs"
  mkdir "$LOGS"
  mkfifo "$DEPLOY_WORK/.bell"
  exec {BELL}<>"$DEPLOY_WORK/.bell"
  trap stop_deploying INT TERM HUP
  # The process for one server need not find all of this out again.
  export D_AQUILA_NODE_EXPORTER_PORT="$NODE_EXPORTER_PORT" D_AQUILA_DCGM_EXPORTER_PORT="$DCGM_EXPORTER_PORT" D_AQUILA_WATCH_DISKS="$WATCH_DISKS"

  [ "${#nodes[@]}" -eq 1 ] || log "Logging in to ${#nodes[@]} servers, $AT_ONCE at a time."
  side_by_side look "$LOOK_SECONDS" "${nodes[@]}"
  for node in "${nodes[@]}"; do
    case "${went["look $node"]:-}" in
      OK) ready+=("$node") ;;
      TIMEOUT) continue ;;
      NAMELESS) nameless+=("$node"); continue ;;
      *) locked+=("$node"); continue ;;
    esac
    ! has_gpu "$node" || gpus+=("$node")
    arch="$(arch_of "$node")"
    [ -z "$arch" ] || found_at "$node" has || wanted["$arch"]="yes"
  done
  # Where the way out is closed without a word, every question would take a while. One is enough.
  for arch in "${!wanted[@]}"; do
    fetch_node_exporter "$arch" || break
  done
  side_by_side node "$INSTALL_SECONDS" ${ready[@]+"${ready[@]}"}
  side_by_side dcgm "$IMAGE_SECONDS" ${gpus[@]+"${gpus[@]}"}
  trap - INT TERM HUP
  write_results FAILED
  for node in ${ready[@]+"${ready[@]}"}; do
    case "${went["node $node"]:-}" in OK|UNREACHABLE) ! found_at "$node" image || forgetful+=("$node") ;; esac
    grep -qiF "\"$node:" "$FILE_SD_DIR/node-exporter.json" 2>/dev/null || unwatched+=("$node")
  done

  # One alone is somebody who wants to see what happens.
  [ "${#nodes[@]}" -ne 1 ] || plain < "$LOGS/${nodes[0]}.log"
  log "Deployment results of this run (the list is $REPORT_DIR/deploy-results.txt):"
  while read -r count kind result; do
    log "  $kind $result, $count: $(with_result "^$kind\$" "$result" | folded)"
  done < <(awk '{ print $1, $3 }' "$DEPLOY_WORK/.results" | sort | uniq -c | sort -k 3,3 -k 2,2)
  if [ "${#locked[@]}" -gt 0 ]; then
    if [ "${#locked[@]}" -le 5 ]; then
      mapfile -t commands < <(printf "ssh-copy-id $SSH_USER@%s\n" "${locked[@]}")
    else
      commands=("for server in ${locked[*]}; do ssh-copy-id $SSH_USER@\$server; done")
    fi
    note "this server could not log in to these servers as $SSH_USER: $(names_of "${locked[@]}"). They have to accept its SSH key:" \
      "다음 서버에 $SSH_USER 계정으로 로그인하지 못했습니다: $(names_of "${locked[@]}"). 켜져 있는지 보고, 이 서버의 SSH 키를 등록하세요." \
      "${commands[@]}"
  fi
  if [ "${#nameless[@]}" -gt 0 ]; then
    note "this server does not know the address of: $(names_of "${nameless[@]}"). Write it into /etc/hosts." \
      "이 서버가 주소를 모르는 이름입니다: $(names_of "${nameless[@]}"). /etc/hosts에 주소를 적으세요."
  fi
  hanging="$(with_result . TIMEOUT | folded)"
  if [ -n "$hanging" ]; then
    note "these servers did not finish in time and were left alone: $hanging. A login that hangs is often waiting for a storage that is away. Log in there by hand to see why." \
      "다음 서버는 시간 안에 끝나지 않아 건너뛰었습니다: $hanging. 로그인이 멈춰 있으면 연결이 끊긴 저장소를 기다리는 경우가 많습니다. 그 서버에 직접 로그인해서 확인하세요."
  fi
  unreachable="$({ with_result '^node' UNREACHABLE | folded | sed "/./s/ /:$NODE_EXPORTER_PORT /g; s/.\$/&:$NODE_EXPORTER_PORT/"
    with_result '^dcgm' UNREACHABLE | folded | sed "/./s/ /:$DCGM_EXPORTER_PORT /g; s/.\$/&:$DCGM_EXPORTER_PORT/"; } | xargs)"
  if [ -n "$unreachable" ]; then
    note "the exporter was started, but this server gets no answer from: $unreachable. A firewall in between keeps the port closed, or the exporter stopped again." \
      "exporter를 실행했지만 이 서버에서 다음 주소로 연결되지 않습니다: $unreachable. 중간의 방화벽이 막고 있거나 exporter가 다시 멈췄습니다."
  fi
  if [ "${#forgetful[@]}" -gt 0 ]; then
    mapfile -t commands < <(image_commands)
    note "these nodes start from an image and forget the exporter at their next start: $(names_of "${forgetful[@]}"). Put it into their image as well:" \
      "다음 노드는 이미지로 부팅하므로, 다시 켜면 설치한 exporter가 사라집니다: $(names_of "${forgetful[@]}"). 노드 이미지에도 넣어 주세요." \
      "${commands[@]}"
  fi
  if [ "${#unwatched[@]}" -gt 0 ] && [ "${#SERVERS[@]}" -gt 0 ] && [ ! -e "$FILE_SD_DIR/node-exporter.json" ]; then
    note "D-aquila does not collect by itself here. Add these servers to the Prometheus that you use:$(printf " %s:$NODE_EXPORTER_PORT" "${unwatched[@]}")" \
      "여기서는 D-aquila가 직접 수집하지 않습니다. 쓰고 있는 Prometheus의 수집 대상에 다음 서버를 더하세요:$(printf " %s:$NODE_EXPORTER_PORT" "${unwatched[@]}")"
  elif [ "${#unwatched[@]}" -gt 0 ] && [ "${#SERVERS[@]}" -gt 0 ]; then
    note "the values of these servers arrive within a minute: $(names_of "${unwatched[@]}"). Only a server that is neither a node of Slurm nor part of a Lustre storage has to be added on the settings page." \
      "다음 서버의 값은 1분 안에 저절로 들어옵니다: $(names_of "${unwatched[@]}"). Slurm 노드도 Lustre 저장소 서버도 아닌 서버만 관리/설정의 '지켜볼 서버'에 이름을 더하세요."
  fi
  if grep -qv ' OK$' "$DEPLOY_WORK/.results"; then
    note "what each server said is in $REPORT_DIR/deploy-logs. Once more, only where it did not work:" \
      "서버마다 나온 내용은 $REPORT_DIR/deploy-logs 폴더에 있습니다. 이유를 고친 뒤 설치하지 못한 서버에만 다시 설치하려면:" "$(again_command)"
    # The installer goes on without them. Whoever named the servers wants to know.
    [ "${#SERVERS[@]}" -eq 0 ]
  fi
}

main() {
  normalize_mode
  if [ "$MODE" = "on-one" ]; then
    MADE="$DEPLOY_WORK/.made"
    on_one "${SERVERS[@]}"
    return
  fi
  if [ "$MODE" = "disks" ]; then
    D_AQUILA_WATCH_DISKS="$WATCH_DISKS" D_AQUILA_OWN_SERVER=true bash <(disks_part; echo "set -e; watch_disks /var/lib/d-aquila/metrics")
    return
  fi
  # Everything of this run, for root alone. No server can have a name with a dot in front.
  export DEPLOY_WORK
  DEPLOY_WORK="$(mktemp -d)"
  trap 'rm -rf "${DEPLOY_WORK:?}"' EXIT
  MADE="$DEPLOY_WORK/.made"
  mkdir "$MADE"
  detect_nodes
  # D-aquila keeps the lists by itself. Only the installer writes them anew.
  [ "${#SERVERS[@]}" -gt 0 ] || write_plan
  case "$MODE" in
    plan|generate-scripts)
      # Neither logs in to a node, but Warewulf on this server says enough.
      if command -v wwctl >/dev/null 2>&1; then
        write_generated_scripts
        local commands
        mapfile -t commands < <(image_commands)
        note "Warewulf starts nodes of this cluster from an image. For the graphs of these nodes, put the exporter into the image:" \
          "이 클러스터의 노드는 Warewulf 이미지로 부팅합니다. 노드 그래프를 보려면 이미지에 exporter를 넣으세요." \
          "${commands[@]}"
      elif [ "$MODE" = "generate-scripts" ]; then
        write_generated_scripts
      fi
      ;;
    deploy)
      deploy
      ;;
  esac
}

main "$@"
