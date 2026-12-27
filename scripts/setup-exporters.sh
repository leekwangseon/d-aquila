#!/usr/bin/env bash
set -euo pipefail

APP_NAME="D-aquila"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
GENERATED_DIR="${D_AQUILA_GENERATED_DIR:-$REPO_ROOT/generated}"
FILE_SD_DIR="$GENERATED_DIR/prometheus/file_sd"
REPORT_DIR="$GENERATED_DIR/exporters"
MODE="${1:-${D_AQUILA_EXPORTER_MODE:-plan}}"
SERVERS=("${@:2}")
SSH_USER="${D_AQUILA_EXPORTER_SSH_USER:-root}"
SSH_OPTS="${D_AQUILA_EXPORTER_SSH_OPTS:--o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new}"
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

usage() {
  cat <<EOF
Usage: scripts/setup-exporters.sh [plan|generate-scripts|deploy|disks]
       scripts/setup-exporters.sh deploy SERVER...

Modes:
  plan              Detect nodes and generate reports/file_sd targets only.
  generate-scripts  Generate reports, file_sd targets, and reusable installer scripts.
  deploy            Generate everything and SSH deploy exporters to detected nodes.
  deploy SERVER...  Install them on these servers only, for example on those of the storage: deploy mds01 oss01 oss02
                    이름을 적은 서버에만 설치합니다. 다른 서버와 수집 목록은 바꾸지 않습니다.
  disks             Only watch the disks and the services of the server on which this runs. The installer does that by itself.

With node_exporter come two small programs that look at the server once a minute: at its disks (scripts/disk-states.py), and at its
services, its folders and its last start (scripts/server-states.py). So D-aquila can show which disk is broken and what stopped. They
only read. To leave both away, set D_AQUILA_WATCH_DISKS=false.
node_exporter와 함께, 1분마다 디스크와 서비스의 상태를 읽는 작은 프로그램 두 개가 들어갑니다. 읽기만 합니다.

A server with a firewall (firewalld or ufw) lets this one in, and nobody else. To leave the firewalls alone, set
D_AQUILA_OPEN_FIREWALL=false.

Environment:
  D_AQUILA_EXPORTER_SSH_USER=root
  D_AQUILA_NODE_EXPORTER_VERSION=$NODE_EXPORTER_VERSION
  D_AQUILA_DCGM_EXPORTER_IMAGE=$DCGM_EXPORTER_IMAGE
EOF
}

normalize_mode() {
  case "$MODE" in
    --plan|plan) MODE="plan" ;;
    --generate-scripts|generate-scripts|scripts) MODE="generate-scripts" ;;
    --deploy|deploy) MODE="deploy" ;;
    --disks|disks) MODE="disks" ;;
    -h|--help|help) usage; exit 0 ;;
    *) die "Unknown exporter setup mode: $MODE" ;;
  esac
  [ "${#SERVERS[@]}" -eq 0 ] || [ "$MODE" = "deploy" ] || die "Only \"deploy\" takes names of servers: ${SERVERS[*]}"
  local server
  for server in ${SERVERS[@]+"${SERVERS[@]}"}; do
    [[ "$server" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "This is no name of a server: $server"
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

LISTS_STAY=""
detect_nodes() {
  mkdir -p "$REPORT_DIR"
  local raw="$REPORT_DIR/scontrol-nodes.txt"
  : > "$REPORT_DIR/all-nodes.txt"
  : > "$REPORT_DIR/gpu-nodes.txt"
  : > "$REPORT_DIR/cpu-nodes.txt"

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
    printf 'localhost\n' > "$REPORT_DIR/all-nodes.txt"
    printf 'localhost\n' > "$REPORT_DIR/cpu-nodes.txt"
    return
  fi

  while IFS= read -r line; do
    local node gpu_total gres cfg_tres
    node="$(printf '%s\n' "$line" | sed -n 's/.*NodeName=\([^ ]*\).*/\1/p')"
    gres="$(printf '%s\n' "$line" | sed -n 's/.*Gres=\([^ ]*\).*/\1/p')"
    cfg_tres="$(printf '%s\n' "$line" | sed -n 's/.*CfgTRES=\([^ ]*\).*/\1/p')"
    [ -n "$node" ] || continue
    printf '%s\n' "$node" >> "$REPORT_DIR/all-nodes.txt"
    gpu_total=0
    if printf '%s %s\n' "$gres" "$cfg_tres" | grep -Eq 'gpu(:|=|/gpu=)[^, ]*[0-9]|gres/gpu=[1-9]'; then
      gpu_total=1
    fi
    if [ "$gpu_total" -eq 1 ]; then
      printf '%s\n' "$node" >> "$REPORT_DIR/gpu-nodes.txt"
    else
      printf '%s\n' "$node" >> "$REPORT_DIR/cpu-nodes.txt"
    fi
  done < "$raw"

  sort -u -o "$REPORT_DIR/all-nodes.txt" "$REPORT_DIR/all-nodes.txt"
  sort -u -o "$REPORT_DIR/gpu-nodes.txt" "$REPORT_DIR/gpu-nodes.txt"
  sort -u -o "$REPORT_DIR/cpu-nodes.txt" "$REPORT_DIR/cpu-nodes.txt"
}

json_targets() {
  local input="$1"
  local port="$2"
  local label="$3"
  local output="$4"
  mkdir -p "$(dirname "$output")"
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
    echo "sudo wwctl $word exec --bind $REPORT_DIR/scripts:/mnt IMAGE /bin/bash /mnt/install-node-exporter-remote.sh"
    echo "(IMAGE: a name that \"wwctl $word list\" shows)"
  else
    echo "Run $REPORT_DIR/scripts/install-node-exporter-remote.sh inside the image, for example with chroot."
  fi
}

# Such a node keeps its system in memory.
starts_from_image() {
  local check='[ -e /warewulf ] || case "$(findmnt -no FSTYPE /)" in rootfs|ramfs|tmpfs|overlay|squashfs) true ;; *) false ;; esac'
  remote "$1" "$check"
}

write_plan() {
  mkdir -p "$FILE_SD_DIR" "$REPORT_DIR"
  if [ -z "$LISTS_STAY" ]; then
    json_targets "$REPORT_DIR/all-nodes.txt" "$NODE_EXPORTER_PORT" "node-exporter" "$FILE_SD_DIR/node-exporter.json"
    json_targets "$REPORT_DIR/gpu-nodes.txt" "$DCGM_EXPORTER_PORT" "dcgm-exporter" "$FILE_SD_DIR/dcgm-exporter.json"
  fi
  if [ ! -f "$FILE_SD_DIR/ipmi-exporter.json" ]; then
    printf '[]\n' > "$FILE_SD_DIR/ipmi-exporter.json"
  fi
  # Prometheus runs as another user than root, and has to read them also where new files are for root alone.
  chmod a+rx "$FILE_SD_DIR"
  chmod a+r "$FILE_SD_DIR"/*.json

  local total cpu gpu
  total="$(wc -l < "$REPORT_DIR/all-nodes.txt" | tr -d ' ')"
  cpu="$(wc -l < "$REPORT_DIR/cpu-nodes.txt" | tr -d ' ')"
  gpu="$(wc -l < "$REPORT_DIR/gpu-nodes.txt" | tr -d ' ')"

  cat > "$REPORT_DIR/install-report.txt" <<EOF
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

  cat > "$REPORT_DIR/exporter-plan.json" <<EOF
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

# Where a node_exporter that somebody else installed looks for the numbers of other programs. Empty: nowhere.
textfile_folder() {
  local process folder=""
  for process in $(pgrep 'node_exporter|prometheus-node' 2>/dev/null || true); do
    folder="$(tr '\0' '\n' < "/proc/$process/cmdline" 2>/dev/null | sed -n 's/^--*collector\.textfile\.directory=//p' | tail -n 1)"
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
  for name in d-aquila-look d-aquila-disks d-aquila-states; do
    [ -e "$units/$name.service" ] || continue
    wrote="$(sed -n 's/^ExecStart=.* --out \([^ ]*\) .*/\1/p' "$units/$name.service" 2>/dev/null || true)"
    systemctl stop "$name.service" >/dev/null 2>&1 || true
    [ -z "$wrote" ] || rm -f "$wrote"
  done
  echo "The disks of this server are not watched any more, and neither are its services and folders."
}

# Once a minute a timer writes down how the disks are and what goes on inside the server, and node_exporter passes it on. It only reads.
watch_disks() {
  local folder="$1" python programs=/opt/d-aquila-exporters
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
  # The timer waits until what it started has ended, and a disk that hangs can take minutes. So it starts something that ends at once and
  # brings the two along. Neither waits for the other: a disk that hangs must not silence the rest.
  cat > /etc/systemd/system/d-aquila-look.service <<SERVICE
[Unit]
Description=D-aquila: once a minute
Wants=d-aquila-disks.service d-aquila-states.service

[Service]
Type=oneshot
ExecStart=/bin/true
SERVICE
  cat > /etc/systemd/system/d-aquila-disks.service <<SERVICE
[Unit]
Description=D-aquila: how the disks of this server are

[Service]
Type=oneshot
ExecStart=$python -I $programs/disk-states.py --out $folder/d-aquila-disks.prom --memory /var/lib/d-aquila/disks.json
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=120
SERVICE
  cat > /etc/systemd/system/d-aquila-states.service <<SERVICE
[Unit]
Description=D-aquila: what goes on inside this server

[Service]
Type=oneshot
ExecStart=$python -I $programs/server-states.py --out $folder/d-aquila-states.prom --memory /run/d-aquila-states.json
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=60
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
  mkdir -p "$REPORT_DIR/scripts"
  cat - <(printf '%s\n' "$OPEN_PORT") <(disks_part) > "$REPORT_DIR/scripts/install-node-exporter-remote.sh" <<'EOF'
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
  cat >> "$REPORT_DIR/scripts/install-node-exporter-remote.sh" <<'EOF'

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

  cat - <(printf '%s\n' "$OPEN_PORT") > "$REPORT_DIR/scripts/install-dcgm-exporter-remote.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
PORT="${DCGM_EXPORTER_PORT:-9400}"
IMAGE="${DCGM_EXPORTER_IMAGE:-nvcr.io/nvidia/k8s/dcgm-exporter:3.3.8-3.6.0-ubuntu22.04}"

EOF
  cat >> "$REPORT_DIR/scripts/install-dcgm-exporter-remote.sh" <<'EOF'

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

  chmod +x "$REPORT_DIR/scripts/"*.sh
  log "Generated reusable remote installer scripts in $REPORT_DIR/scripts"
}

# Nodes often have no way to the internet. This server loads the program once and passes it on.
# Where the way out is closed without a word, every question would take minutes. One is enough.
NO_DOWNLOAD=""
bring_node_exporter() {
  local node="$1" arch name file base="/opt/d-aquila-exporters/node-exporter"
  arch="$(remote "$node" "uname -m")" || return 0
  case "$arch" in
    x86_64) arch="amd64" ;;
    aarch64) arch="arm64" ;;
    *) return 0 ;;
  esac
  name="node_exporter-$NODE_EXPORTER_VERSION"
  ! remote "$node" "$base/node_exporter --version 2>&1 | grep -F 'version $NODE_EXPORTER_VERSION ' >/dev/null" || return 0
  file="$REPORT_DIR/downloads/$name.linux-$arch.tar.gz"
  if [ ! -s "$file" ]; then
    [ -z "$NO_DOWNLOAD" ] || return 0
    mkdir -p "$REPORT_DIR/downloads"
    # Without internet here, the node may still have some.
    if ! curl -fsSL --connect-timeout 10 --max-time 300 "https://github.com/prometheus/node_exporter/releases/download/v$NODE_EXPORTER_VERSION/$name.linux-$arch.tar.gz" -o "$file.part"; then
      NO_DOWNLOAD="yes"
      return 0
    fi
    mv "$file.part" "$file"
  fi
  feed "$node" "mkdir -p $base && cat > $base/archive.part && mv $base/archive.part $base/$name.tgz" < "$file" || true
}

deploy_node_exporter() {
  log "Deploying node-exporter to $1"
  bring_node_exporter "$1"
  feed "$1" "NODE_EXPORTER_VERSION='$NODE_EXPORTER_VERSION' NODE_EXPORTER_PORT='$NODE_EXPORTER_PORT' D_AQUILA_OPEN_FIREWALL='$OPEN_FIREWALL' D_AQUILA_WATCH_DISKS='$WATCH_DISKS' bash -s" < "$REPORT_DIR/scripts/install-node-exporter-remote.sh"
}

deploy_dcgm_exporter() {
  log "Deploying dcgm-exporter to $1"
  feed "$1" "DCGM_EXPORTER_PORT='$DCGM_EXPORTER_PORT' DCGM_EXPORTER_IMAGE='$DCGM_EXPORTER_IMAGE' D_AQUILA_OPEN_FIREWALL='$OPEN_FIREWALL' bash -s" < "$REPORT_DIR/scripts/install-dcgm-exporter-remote.sh"
}

# Prometheus asks from this server. So the last question is whether it gets an answer here.
answers() {
  local try
  command -v curl >/dev/null 2>&1 || return 0
  for try in $(seq "$3"); do
    ! curl -fsS --noproxy '*' --max-time 3 -o /dev/null "http://$1:$2/metrics" 2>/dev/null || return 0
    sleep "${D_AQUILA_EXPORTER_PAUSE:-2}"
  done
  return 1
}

# Slurm knows which of its nodes have a GPU. Any other server is asked.
has_gpu() {
  grep -qxF "$1" "$REPORT_DIR/gpu-nodes.txt" || { ! grep -qxF "$1" "$REPORT_DIR/all-nodes.txt" && ! is_here "$1" && remote "$1" "nvidia-smi -L 2>/dev/null | grep GPU >/dev/null"; }
}

# Install one kind of exporter on a server and write down how it went.
install_on() {
  local kind="$1" node="$2" port="$3" patience="$4" result="OK"
  if ! "deploy_${kind}_exporter" "$node"; then
    result="FAILED"
  elif ! answers "$node" "$port" "$patience"; then
    result="UNREACHABLE"
    unreachable="$unreachable $node:$port"
  fi
  printf '%s-exporter %s %s\n' "$kind" "$node" "$result" >> "$REPORT_DIR/deploy-results.txt"
  [ "$result" != "FAILED" ]
}

deploy() {
  local node forgetful="" locked="" nameless="" unreachable="" unwatched="" commands nodes=() gpus=()
  write_generated_scripts
  : > "$REPORT_DIR/deploy-results.txt"
  if [ "${#SERVERS[@]}" -gt 0 ]; then
    mapfile -t nodes < <(printf '%s\n' "${SERVERS[@]}" | sort -u)
  else
    mapfile -t nodes < "$REPORT_DIR/all-nodes.txt"
  fi

  for node in "${nodes[@]}"; do
    if ! remote "$node" "hostname >/dev/null"; then
      if getent hosts "$node" >/dev/null 2>&1; then locked="$locked $node"; else nameless="$nameless $node"; fi
      printf 'ssh %s FAILED\n' "$node" >> "$REPORT_DIR/deploy-results.txt"
      continue
    fi
    if install_on node "$node" "$NODE_EXPORTER_PORT" 4; then
      ! starts_from_image "$node" || forgetful="$forgetful $node"
    fi
    ! has_gpu "$node" || gpus+=("$node")
    grep -qiF "\"$node:" "$FILE_SD_DIR/node-exporter.json" 2>/dev/null || unwatched="$unwatched $node"
  done
  for node in ${gpus[@]+"${gpus[@]}"}; do
    install_on dcgm "$node" "$DCGM_EXPORTER_PORT" 15 || true
  done

  log "Deployment results ($REPORT_DIR/deploy-results.txt):"
  while IFS= read -r node; do
    log "  $node"
  done < "$REPORT_DIR/deploy-results.txt"
  if [ -n "$locked" ]; then
    mapfile -t commands < <(printf "ssh-copy-id $SSH_USER@%s\n" $locked)
    note "this server could not log in to these servers as $SSH_USER:$locked. They have to accept its SSH key. Then run this script again:" \
      "다음 서버에 $SSH_USER 계정으로 로그인하지 못했습니다:$locked. 이 서버의 SSH 키를 등록한 뒤 다시 실행하세요." \
      "${commands[@]}"
  fi
  if [ -n "$nameless" ]; then
    note "this server does not know the address of:$nameless. Write it into /etc/hosts, then run this script again." \
      "이 서버가 주소를 모르는 이름입니다:$nameless. /etc/hosts에 주소를 적은 뒤 다시 실행하세요."
  fi
  if [ -n "$unreachable" ]; then
    note "the exporter was started, but this server gets no answer from:$unreachable. A firewall in between keeps the port closed, or the exporter stopped again." \
      "exporter를 실행했지만 이 서버에서 다음 주소로 연결되지 않습니다:$unreachable. 중간의 방화벽이 막고 있거나 exporter가 다시 멈췄습니다."
  fi
  if [ -n "$forgetful" ]; then
    mapfile -t commands < <(image_commands)
    note "these nodes start from an image and forget the exporter at their next start:$forgetful. Put it into their image as well:" \
      "다음 노드는 이미지로 부팅하므로, 다시 켜면 설치한 exporter가 사라집니다:$forgetful. 노드 이미지에도 넣어 주세요." \
      "${commands[@]}"
  fi
  if [ -n "$unwatched" ] && [ "${#SERVERS[@]}" -gt 0 ] && [ ! -e "$FILE_SD_DIR/node-exporter.json" ]; then
    note "D-aquila does not collect by itself here. Add these servers to the Prometheus that you use:$(printf " %s:$NODE_EXPORTER_PORT" $unwatched)" \
      "여기서는 D-aquila가 직접 수집하지 않습니다. 쓰고 있는 Prometheus의 수집 대상에 다음 서버를 더하세요:$(printf " %s:$NODE_EXPORTER_PORT" $unwatched)"
  elif [ -n "$unwatched" ] && [ "${#SERVERS[@]}" -gt 0 ]; then
    note "the values of these servers arrive within a minute:$unwatched. Only a server that is neither a node of Slurm nor part of a Lustre storage has to be added on the settings page." \
      "다음 서버의 값은 1분 안에 저절로 들어옵니다:$unwatched. Slurm 노드도 Lustre 저장소 서버도 아닌 서버만 관리/설정의 '지켜볼 서버'에 이름을 더하세요."
  fi
  # The installer goes on without them. Whoever named the servers wants to know.
  [ "${#SERVERS[@]}" -eq 0 ] || ! grep -q -e FAILED -e UNREACHABLE "$REPORT_DIR/deploy-results.txt"
}

main() {
  normalize_mode
  if [ "$MODE" = "disks" ]; then
    D_AQUILA_WATCH_DISKS="$WATCH_DISKS" bash <(disks_part; echo "set -e; watch_disks /var/lib/d-aquila/metrics")
    return
  fi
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
