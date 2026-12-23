#!/usr/bin/env bash
set -euo pipefail

APP_NAME="D-aquila"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_DIR="${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}"
OLD_ENV=""

# sudo looks in fewer places. Slurm built from source is usually in one of these.
export PATH="$PATH:/usr/local/bin:/opt/slurm/bin"

# Written to the settings only when this run sets them. The program has its own defaults.
OPTIONAL_SETTINGS="D_AQUILA_LOGIN_MAX_FAILURES D_AQUILA_LOGIN_BLOCK_MINUTES D_AQUILA_ENABLE_JUPYTER D_AQUILA_JUPYTER_SETUP D_AQUILA_JUPYTER_PORTS"

# An update keeps the settings of the previous install, unless this run sets them.
# The install mode and the bundled Prometheus are decided anew every time.
load_previous_settings() {
  local line name value
  [ -f "$INSTALL_DIR/.env" ] || return 0
  OLD_ENV="$(tr -d '\r' < "$INSTALL_DIR/.env")"
  while IFS= read -r line; do
    name="${line%%=*}"
    value="${line#*=}"
    case "$name" in
      D_AQUILA_PROMETHEUS_URL|D_AQUILA_ENABLE_SUBMIT|D_AQUILA_COMMAND_TIMEOUT|D_AQUILA_AUTH_MODE|\
      D_AQUILA_AUTH_SESSION_SECONDS|D_AQUILA_COOKIE_SECURE|D_AQUILA_HOME_DIR|D_AQUILA_MAX_UPLOAD_GB) ;;
      *) continue ;;
    esac
    case "$value" in
      \"*\"|\'*\') value="${value:1:${#value}-2}" ;;
    esac
    [ -n "${!name:-}" ] || printf -v "$name" '%s' "$value"
  done <<< "$OLD_ENV"
}
load_previous_settings

PROMETHEUS_URL="${D_AQUILA_PROMETHEUS_URL:-http://localhost:9090}"
PROMETHEUS_URL="${PROMETHEUS_URL%/}"
ENABLE_SUBMIT="${D_AQUILA_ENABLE_SUBMIT:-false}"
EXPORTER_MODE="${D_AQUILA_EXPORTER_MODE:-}"
BUNDLED_PROMETHEUS="${D_AQUILA_BUNDLED_PROMETHEUS:-auto}"

log() {
  printf '[%s] %s\n' "$APP_NAME" "$*"
}

# What an administrator should know or do: in English, in Korean, then commands to copy.
# All of it is told at the end, because Docker fills many screens before that.
NOTES=()
note() {
  local line
  NOTES+=("NOTE: $1" "참고: $2")
  shift 2
  for line in "$@"; do
    NOTES+=("      $line")
  done
}

tell_notes() {
  local line
  for line in ${NOTES[@]+"${NOTES[@]}"}; do
    log "$line"
  done
  NOTES=()
}
trap tell_notes EXIT

die() {
  tell_notes
  printf '[%s] ERROR: %s\n' "$APP_NAME" "$*" >&2
  exit 1
}

need_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "Run as root or with sudo for one-click installation."
  fi
}

choose_exporter_mode() {
  local requested="${1:-}"

  if [ -n "$requested" ]; then
    EXPORTER_MODE="$requested"
  fi

  if [ -n "$EXPORTER_MODE" ]; then
    case "$EXPORTER_MODE" in
      plan|generate-scripts|deploy) return ;;
      *) die "Unknown install mode: $EXPORTER_MODE. Use plan, generate-scripts, or deploy." ;;
    esac
  fi

  if [ -t 0 ]; then
    printf '\n'
    printf 'D-aquila install mode\n'
    printf '  1) plan             Detect nodes and generate Prometheus targets only\n'
    printf '  2) generate-scripts Generate reusable remote exporter scripts\n'
    printf '  3) deploy           SSH deploy exporters to detected nodes\n'
    printf '\n'
    printf 'Select mode [1]: '
    read -r answer
    case "${answer:-1}" in
      1|plan) EXPORTER_MODE="plan" ;;
      2|generate-scripts|scripts) EXPORTER_MODE="generate-scripts" ;;
      3|deploy) EXPORTER_MODE="deploy" ;;
      *) die "Unknown install mode selection: $answer" ;;
    esac
  else
    EXPORTER_MODE="plan"
    log "No interactive terminal detected. Using safe default install mode: plan"
  fi
}

# Do two IPv4 ranges such as 172.17.0.0/16 share an address? A single address is a range too.
overlap() {
  local IFS=./ a b bits mask
  a=($1) b=($2)
  bits="${a[4]:-32}"
  [ "${b[4]:-32}" -ge "$bits" ] || bits="${b[4]}"
  mask=$((0xffffffff << (32 - bits) & 0xffffffff))
  (( ((a[0] << 24 | a[1] << 16 | a[2] << 8 | a[3]) & mask) == ((b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]) & mask) ))
}

overlaps_any() {
  local range="$1" other
  shift
  for other in "$@"; do
    overlap "$range" "$other" && return 0
  done
  return 1
}

# How to give Docker a setting before it starts.
docker_setting() {
  if [ -s /etc/docker/daemon.json ]; then
    echo "Add to /etc/docker/daemon.json: $1"
  else
    echo "sudo mkdir -p /etc/docker && echo '{$1}' | sudo tee /etc/docker/daemon.json"
  fi
}

# As soon as Docker starts it takes 172.17.0.0/16 for itself, or the next free range. It keeps clear of the networks this
# server is connected to, but does not know those behind a router. Whoever is there could not be reached any more.
check_docker_networks() {
  local connected routed peers second range own="" near="" cut="" net base
  ! grep -qsE '"(bip|default-address-pools)"' /etc/docker/daemon.json || return 0
  connected="$(ip -4 route show 2>/dev/null | awk '/^[0-9]/ && !/ via | dev (docker|br-)/ {print $1}' || true)"
  # A range wider than /8 stands for "everything else", like the default route.
  routed="$(ip -4 route show 2>/dev/null | awk '/^[0-9].* via / {split($1, part, "/"); if (part[2] == "" || part[2] >= 8) print $1}' || true)"
  peers="$(ss -4tnH state established 2>/dev/null | awk '$4 ~ /^[0-9]/ {sub(/:.*/, "", $4); print $4}' | sort -u || true)"

  for second in {17..31}; do
    range="172.$second.0.0/16"
    if ! overlaps_any "$range" $connected; then
      own="${own:-$range}"
    fi
  done
  for net in $connected; do
    ! overlaps_any "$net" 172.17.0.0/16 172.18.0.0/15 172.20.0.0/14 172.24.0.0/13 || near="$near $net"
  done
  for net in $routed $peers; do
    ! overlap "$net" "${own:-172.17.0.0/16}" || cut="$cut $net"
  done
  [ -n "$near$cut" ] || return 0

  for base in 10.213.0.0/16 192.168.208.0/20 100.90.0.0/16; do
    overlaps_any "$base" $connected $routed $peers || break
  done
  if [ -n "$cut" ]; then
    note "Docker would take the range $own for itself. This server could then no longer reach:$cut. Give Docker another range first, then run this script again:" \
      "Docker가 켜지면 $own 대역을 가져갑니다. 그러면 이 서버에서 다음 주소로 갈 수 없게 됩니다:$cut. 먼저 Docker에 다른 대역을 정해 준 뒤 이 스크립트를 다시 실행하세요." \
      "$(docker_setting "\"default-address-pools\": [{\"base\": \"$base\", \"size\": 24}]")"
    die "Stopped before Docker starts. Nothing was changed."
  fi
  note "the network$near of this server lies in the ranges that Docker uses for container networks (172.17-172.31). D-aquila makes no such network, and Docker keeps clear of networks it can see. If other containers will run here, give Docker another range:" \
    "이 서버의 네트워크$near 는 Docker가 컨테이너 네트워크에 쓰는 대역(172.17-172.31) 안에 있습니다. D-aquila는 그런 네트워크를 만들지 않고, Docker도 직접 연결된 대역은 피합니다. 이 서버에서 다른 컨테이너도 쓸 예정이면 Docker에 다른 대역을 정해 주세요." \
    "$(docker_setting "\"default-address-pools\": [{\"base\": \"$base\", \"size\": 24}]")"
}

# What firewalld lets through, one setting a line.
firewall_opens() {
  firewall-cmd "$@" --list-all-zones 2>/dev/null | awk '
    /^[^ \t]/ { zone = $1 }
    $1 ~ /^(sources|services|ports|protocols|forward-ports|source-ports):$/ {
      for (i = 2; i <= NF; i += 1) print zone ": " substr($1, 1, length($1) - 2) " " $i
    }
    $1 == "masquerade:" && $2 == "yes" { print zone ": masquerade" }
    /^[ \t]+port=/ || (/^[ \t]+rule / && / accept/) { sub(/^[ \t]+/, ""); print zone ": " $0 }' | sort -u || true
}

# When Docker starts for the first time it makes firewalld read its files again. What was opened without being saved is closed then.
check_firewall_saved() {
  local lost
  command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1 || return 0
  ! firewall-cmd --permanent --get-zones 2>/dev/null | tr ' ' '\n' | grep -qx docker || return 0
  lost="$(comm -23 <(firewall_opens) <(firewall_opens --permanent) | head -n 12 | paste -sd ';' | sed 's/;/; /g')"
  [ -n "$lost" ] || return 0
  note "the firewall of this server has settings that nobody saved. When Docker starts for the first time, the firewall reads its files again, and these would be gone: $lost. Save them (or drop them), then run this script again:" \
    "이 서버의 방화벽에 저장하지 않은 설정이 있습니다. Docker가 처음 켜질 때 방화벽이 설정 파일을 다시 읽어 다음 설정이 사라집니다: $lost. 저장하거나 지운 뒤 이 스크립트를 다시 실행하세요." \
    "sudo firewall-cmd --runtime-to-permanent   # save them / 저장" \
    "sudo firewall-cmd --reload                 # drop them / 지우기"
  die "Stopped before Docker starts. Nothing was changed."
}

saved_kernel_settings() {
  cat /etc/sysctl.conf /etc/ufw/sysctl.conf /{etc,run,usr/local/lib,usr/lib,lib}/sysctl.d/*.conf 2>/dev/null || true
}

# A server that is the way out for compute nodes forwards their packets. Docker leaves that alone when it finds it switched on.
# When Docker has to switch it on itself, it drops everything that is forwarded for others.
check_forwarding() {
  [ "$(sysctl -n net.ipv4.ip_forward 2>/dev/null)" = 1 ] || return 0
  ! saved_kernel_settings | grep -qE '^[[:space:]]*-?net[./]ipv4[./](ip_forward|conf[./]all[./]forwarding)[[:space:]]*=[[:space:]]*1' || return 0
  # firewalld switches it on for a zone that masquerades, and starts before Docker.
  ! firewall_opens --permanent | grep -q ': masquerade$' || return 0
  note "this server forwards packets for other machines (ip_forward), but no file keeps that. After a restart Docker could be the first to switch it on, and it then blocks what compute nodes send through this server. Keep the setting:" \
    "이 서버는 다른 장비의 통신을 대신 전달합니다(ip_forward). 그런데 그 설정이 파일에 저장되어 있지 않습니다. 서버를 다시 켜면 Docker가 먼저 이 기능을 켜면서 전달을 막아, 계산 노드가 이 서버를 거쳐 밖으로 나가지 못할 수 있습니다. 설정을 저장해 두세요." \
    "echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/90-forward.conf"
}

# Rocky Linux 10 keeps modules that Docker needs in a package of their own. Docker brings only those of the newest kernel along,
# and does not start until the server runs that one. So get the ones for the running kernel first.
add_kernel_modules() {
  local kernel
  kernel="$(uname -r)"
  # Kernels from elsewhere, and the one a container runs on, have no such package.
  if ! rpm -q "kernel-core-$kernel" >/dev/null 2>&1 || modinfo xt_addrtype >/dev/null 2>&1; then
    return 0
  fi
  log "The running kernel lacks modules that Docker needs. Installing kernel-modules-extra-$kernel."
  if ! dnf install -y "kernel-modules-extra-$kernel"; then
    note "the package kernel-modules-extra for the running kernel $kernel could not be installed. Docker needs it. Old ones are removed from the download servers after a while. Install the newest kernel, restart this server when nobody needs it, then run this script again. Check first that the drivers of this server (GPU, InfiniBand, Lustre) support that kernel:" \
      "Docker에 필요한 커널 부품(kernel-modules-extra)을 설치하지 못했습니다. 실행 중인 커널 $kernel 용은 오래되어 배포가 끝났을 수 있습니다. 최신 커널을 설치하고, 서버를 써도 되는 시간에 다시 켠 뒤 이 스크립트를 다시 실행하세요. 그 전에 GPU, InfiniBand, Lustre 드라이버가 새 커널을 지원하는지 확인하세요." \
      "sudo dnf install -y kernel kernel-modules-extra" \
      "sudo reboot"
    die "Stopped before Docker is installed. Nothing was changed."
  fi
}

install_docker() {
  # Podman answers to the name "docker" where the package podman-docker is installed.
  if docker --version 2>/dev/null | grep -qi podman; then
    die "The docker command on this server is Podman. D-aquila needs Docker Engine: remove podman-docker (dnf remove podman-docker), then rerun this script."
  fi
  docker info >/dev/null 2>&1 && return
  check_docker_networks
  check_firewall_saved
  check_forwarding
  add_kernel_modules

  if ! command -v docker >/dev/null 2>&1; then
    log "Docker not found. Installing Docker Engine."
    if command -v apt-get >/dev/null 2>&1; then
      apt-get update
      apt-get install -y ca-certificates curl
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y ca-certificates curl
    elif command -v yum >/dev/null 2>&1; then
      yum install -y ca-certificates curl
    else
      die "Unsupported Linux distribution. Install Docker, then rerun this script."
    fi
    curl -fsSL https://get.docker.com | sh
  fi

  # Unlike Ubuntu, Rocky Linux does not start Docker after installing it.
  systemctl enable --now docker >/dev/null 2>&1 || true
  docker info >/dev/null 2>&1 || die "Docker is installed but does not run. See: systemctl status docker"
}

compose_cmd() {
  if docker compose version >/dev/null 2>&1; then
    echo "docker compose"
    return
  fi
  if command -v docker-compose >/dev/null 2>&1; then
    echo "docker-compose"
    return
  fi
  die "Docker Compose is not available after Docker installation."
}

# Asks what D-aquila will ask. Cockpit, which Rocky Linux offers on port 9090, says 200 to every address.
is_prometheus() {
  local answer
  answer="$(curl -fsS --noproxy '*' -m 10 "$1/api/v1/query?query=1" 2>/dev/null)" || return 1
  [[ "$answer" == *'"status":"success"'* ]]
}

# The bundled Prometheus listens on the port in its address.
prometheus_port() {
  if [[ "$PROMETHEUS_URL" =~ ^http://(localhost|127\.0\.0\.1):([0-9]+) ]]; then
    echo "${BASH_REMATCH[2]}"
  else
    echo 9090
  fi
}

port_in_use() {
  [ -n "$(ss -ltnH "sport = :$1" 2>/dev/null)" ]
}

detect_prometheus() {
  local url port taken
  case "$BUNDLED_PROMETHEUS" in
    true|false|auto) ;;
    *) die "D_AQUILA_BUNDLED_PROMETHEUS must be true, false, or auto." ;;
  esac

  for url in "$PROMETHEUS_URL" "http://localhost:9090" "http://127.0.0.1:9090"; do
    if is_prometheus "$url"; then
      PROMETHEUS_URL="$url"
      BUNDLED_PROMETHEUS="false"
      log "Detected existing Prometheus at $PROMETHEUS_URL. Bundled Prometheus will not be started."
      return
    fi
  done

  if [ "$BUNDLED_PROMETHEUS" = "false" ]; then
    log "Bundled Prometheus is disabled. Using configured URL: $PROMETHEUS_URL"
    return
  fi

  # Somebody chose a Prometheus on another server. It may only be away for a moment.
  if [ "$BUNDLED_PROMETHEUS" = "auto" ] && [[ ! "$PROMETHEUS_URL" =~ ^http://(localhost|127\.0\.0\.1)(:|/|$) ]]; then
    BUNDLED_PROMETHEUS="false"
    note "the Prometheus at $PROMETHEUS_URL does not answer. The graphs stay empty until it does." \
      "$PROMETHEUS_URL 의 Prometheus가 응답하지 않습니다. 응답할 때까지 그래프가 비어 있습니다." \
      "sudo D_AQUILA_BUNDLED_PROMETHEUS=true bash scripts/install.sh   # to use the bundled one instead"
    return
  fi

  port="$(prometheus_port)"
  if port_in_use "$port"; then
    taken="$port"
    for port in 9091 9092 9093 9094 9095 9096 9097 9098 9099; do
      port_in_use "$port" || break
    done
    port_in_use "$port" && die "Ports $taken and 9091-9099 are in use. Choose one: D_AQUILA_PROMETHEUS_URL=http://localhost:<port>"
    log "Port $taken belongs to another program (on Rocky Linux often Cockpit). The bundled Prometheus uses port $port."
  fi
  BUNDLED_PROMETHEUS="true"
  PROMETHEUS_URL="http://localhost:$port"
  log "Bundled Prometheus will be started at $PROMETHEUS_URL"
}

preflight() {
  local name
  log "Running preflight checks."
  for name in $OPTIONAL_SETTINGS; do
    case "${!name:-}" in
      *\'*|*$'\n'*) die "$name must be one line without single quotes." ;;
    esac
  done
  command -v curl >/dev/null 2>&1 || die "curl is required."

  if [ ! -f "$REPO_ROOT/docker-compose.yml" ] || [ ! -f "$REPO_ROOT/Dockerfile" ]; then
    die "Could not find d-aquila project root. Run this script from a complete git clone."
  fi

  if command -v squeue >/dev/null 2>&1; then
    log "Detected Slurm client on host."
  else
    log "Slurm client not found on host. The container image includes slurm-client, but host Slurm config must be mounted."
  fi

  if [ -d /etc/slurm ] || [ -d /etc/slurm-llnl ]; then
    log "Detected Slurm configuration directory."
  else
    log "No /etc/slurm or /etc/slurm-llnl found. Mount or provide Slurm config before expecting Slurm APIs to work."
  fi

  if [ -S /run/munge/munge.socket.2 ] || [ -S /var/run/munge/munge.socket.2 ]; then
    log "Detected Munge socket."
  else
    log "Munge socket not detected. Read-only Slurm commands may fail until Munge is available."
  fi

  detect_prometheus
}

# Homes that autofs connects while the container runs only show up there when the server shares its mounts.
# Servers started by systemd do. Elsewhere Docker would refuse to start the container with "rslave".
home_propagation() {
  case "$(findmnt -no PROPAGATION -T "${D_AQUILA_HOME_DIR:-/home}" 2>/dev/null | tail -n 1)" in
    private|unbindable) echo rprivate ;;
    *) echo rslave ;;
  esac
}

install_files() {
  log "Installing files from $REPO_ROOT to $INSTALL_DIR"
  mkdir -p "$INSTALL_DIR/generated/prometheus/file_sd"

  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude .git \
      --exclude .agents \
      --exclude .venv \
      --exclude /generated \
      --exclude /docker-compose.override.yml \
      --exclude /.env \
      "$REPO_ROOT/" "$INSTALL_DIR/"
  else
    (cd "$REPO_ROOT" && tar \
        --exclude .git \
        --exclude .agents \
        --exclude .venv \
        --exclude ./generated \
        --exclude ./docker-compose.override.yml \
        --exclude ./.env \
        -cf - .) | tar -C "$INSTALL_DIR" -xf -
  fi
  sed -i "s/localhost:9090/localhost:$(prometheus_port)/" "$INSTALL_DIR/prometheus/prometheus.yml"
}

# Older versions kept settings inside the container. Bring them along before it is replaced.
keep_container_settings() {
  local name
  for name in d-aquila-config.json audit.log; do
    if [ ! -f "$INSTALL_DIR/generated/$name" ]; then
      docker cp "d-aquila:/app/generated/$name" "$INSTALL_DIR/generated/$name" >/dev/null 2>&1 || continue
      chmod 600 "$INSTALL_DIR/generated/$name"
    fi
  done
}

write_env() {
  local line name value
  cat > "$INSTALL_DIR/.env" <<EOF
D_AQUILA_PROMETHEUS_URL=$PROMETHEUS_URL
D_AQUILA_PROMETHEUS_PORT=$(prometheus_port)
D_AQUILA_ENABLE_SUBMIT=$ENABLE_SUBMIT
D_AQUILA_COMMAND_TIMEOUT=${D_AQUILA_COMMAND_TIMEOUT:-10}
D_AQUILA_AUTH_MODE=${D_AQUILA_AUTH_MODE:-pam}
D_AQUILA_AUTH_SESSION_SECONDS=${D_AQUILA_AUTH_SESSION_SECONDS:-28800}
D_AQUILA_COOKIE_SECURE=${D_AQUILA_COOKIE_SECURE:-false}
D_AQUILA_HOME_DIR=${D_AQUILA_HOME_DIR:-/home}
D_AQUILA_HOME_PROPAGATION=$(home_propagation)
D_AQUILA_MAX_UPLOAD_GB=${D_AQUILA_MAX_UPLOAD_GB:-10}
D_AQUILA_EXPORTER_MODE=$EXPORTER_MODE
D_AQUILA_BUNDLED_PROMETHEUS=$BUNDLED_PROMETHEUS
EOF
  for name in $OPTIONAL_SETTINGS; do
    value="${!name:-}"
    [ -z "$value" ] || printf "%s='%s'\n" "$name" "$value" >> "$INSTALL_DIR/.env"
  done
  # Lines an administrator added by hand, such as D_AQUILA_SITE_NAME.
  while IFS= read -r line; do
    name="${line%%=*}"
    [ -n "$line" ] || continue
    grep -q "^$name=" "$INSTALL_DIR/.env" || printf '%s\n' "$line" >> "$INSTALL_DIR/.env"
  done <<< "$OLD_ENV"
}

setup_exporters() {
  log "Preparing exporter setup in '$EXPORTER_MODE' mode."
  cd "$INSTALL_DIR"
  chmod +x scripts/setup-exporters.sh || true
  scripts/setup-exporters.sh "$EXPORTER_MODE"
}

start_app() {
  local compose
  compose="$(compose_cmd)"
  log "Building and starting d-aquila."
  cd "$INSTALL_DIR"
  if [ "$BUNDLED_PROMETHEUS" = "true" ]; then
    COMPOSE_PROFILES=bundled-prometheus $compose up -d --build
  else
    $compose up -d --build d-aquila
  fi
}

# Do D-aquila and Slurm answer? Otherwise empty screens would be the first sign that something is wrong.
check_answers() {
  local tries=60 answer
  until answer="$(curl -fsS --noproxy '*' -m 5 http://localhost:8000/api/health 2>/dev/null)"; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
      note "D-aquila does not answer. Its log says why:" "D-aquila가 응답하지 않습니다. 이유는 로그에 있습니다." "docker logs --tail 50 d-aquila"
      return
    fi
    sleep 2
  done
  if [[ "$answer" != *"\"prometheus_url\":\"$PROMETHEUS_URL\""* ]]; then
    note "another address of Prometheus was saved on the settings screen, and D-aquila uses that one. If the graphs stay empty, change it there to $PROMETHEUS_URL" \
      "설정 화면에 저장된 다른 Prometheus 주소를 쓰고 있습니다. 그래프가 비어 있으면 설정 화면에서 $PROMETHEUS_URL 로 바꾸세요."
  fi

  command -v sinfo >/dev/null 2>&1 || [ -f /etc/slurm/slurm.conf ] || [ -f /etc/slurm-llnl/slurm.conf ] || return 0
  answer="$(docker exec d-aquila python -c '
from fastapi import HTTPException
from backend import language, slurm_jobs
try:
    place = {"host": "this server", "local": "the container"}[slurm_jobs.active_client()]
    print("Slurm answers: %s, commands of %s" % (slurm_jobs.run_slurm(["sinfo", "--version"]).strip(), place))
except HTTPException as exc:
    print(language.say(exc.detail, "en").replace("\n", " "), exc.detail.replace("\n", " "), sep="\n")
' 2>/dev/null || true)"
  case "$answer" in
    "Slurm answers"*) log "$answer" ;;
    ?*)
      note "D-aquila cannot use Slurm yet. ${answer%%$'\n'*}" "D-aquila가 아직 Slurm을 쓸 수 없습니다. ${answer#*$'\n'}"
      command -v sinfo >/dev/null 2>&1 || note "this server has no Slurm commands, and those in the container may be too old for your cluster. Install the Slurm client packages of the cluster here. D-aquila then uses them." \
        "이 서버에 Slurm 명령이 없고, 컨테이너에 든 명령은 클러스터보다 오래된 버전일 수 있습니다. 클러스터와 같은 버전의 Slurm 클라이언트 패키지를 이 서버에 설치하면 D-aquila가 그것을 씁니다."
      ;;
  esac
}

# Permissions saved by an older version stay as they were, so say it when that shuts people out.
check_user_permission() {
  local code=0
  [ -f "$INSTALL_DIR/generated/d-aquila-config.json" ] || return 0
  docker exec d-aquila python -c '
import json, sys
model = json.load(open("/app/generated/d-aquila-config.json")).get("access_model") or {}
roles = (model.get("permissions") or {}).get("jobs.submit", ["user"])
sys.exit(0 if "user" in roles else 3)
' >/dev/null 2>&1 || code=$?
  if [ "$code" -eq 3 ]; then
    note "ordinary users cannot submit jobs, because the saved permissions do not allow it. To allow it, add \"user\" to jobs.submit in the permission table of the settings screen." \
      "저장된 권한 때문에 일반 사용자는 작업을 제출할 수 없습니다. 허용하려면 설정 화면의 권한 표에서 jobs.submit에 \"user\"를 추가하세요."
  fi
}

# Rocky Linux closes every port but SSH by default. Opening one is up to the administrator.
check_firewall() {
  # Behind an HTTPS proxy the port stays closed on purpose.
  [ "${D_AQUILA_COOKIE_SECURE:-false}" != "true" ] || return 0
  command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1 || return 0
  firewall-cmd --query-port=8000/tcp >/dev/null 2>&1 && return 0
  note "the firewall of this server keeps other computers away from port 8000. To let them in:" \
    "이 서버의 방화벽 때문에 다른 컴퓨터에서 8000 포트에 접속할 수 없습니다. 열려면 다음을 실행하세요." \
    "sudo firewall-cmd --permanent --add-port=8000/tcp && sudo firewall-cmd --reload"
}

main() {
  need_root
  choose_exporter_mode "${1:-}"
  install_docker
  preflight
  install_files
  keep_container_settings
  write_env
  setup_exporters
  start_app
  check_answers
  check_user_permission
  check_firewall
  tell_notes
  log "Installation complete."
  log "Open http://<login-node>:8000"
  log "Exporter report: $INSTALL_DIR/generated/exporters/install-report.txt"
}

main "$@"
