#!/usr/bin/env bash
set -euo pipefail

APP_NAME="D-aquila"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_DIR="${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}"
OLD_ENV=""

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
ENABLE_SUBMIT="${D_AQUILA_ENABLE_SUBMIT:-false}"
EXPORTER_MODE="${D_AQUILA_EXPORTER_MODE:-}"
BUNDLED_PROMETHEUS="${D_AQUILA_BUNDLED_PROMETHEUS:-auto}"

log() {
  printf '[%s] %s\n' "$APP_NAME" "$*"
}

die() {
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

# Unlike Ubuntu, Rocky Linux does not start Docker after installing it.
start_docker() {
  docker info >/dev/null 2>&1 && return
  systemctl enable --now docker >/dev/null 2>&1 || true
  docker info >/dev/null 2>&1 || die "Docker is installed but does not run. See: systemctl status docker"
}

install_docker() {
  if command -v docker >/dev/null 2>&1; then
    # Podman answers to the name "docker" where the package podman-docker is installed.
    if docker --version 2>/dev/null | grep -qi podman; then
      die "The docker command on this server is Podman. D-aquila needs Docker Engine: remove podman-docker (dnf remove podman-docker), then rerun this script."
    fi
    start_docker
    return
  fi

  log "Docker not found. Installing Docker Engine."
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    apt-get install -y ca-certificates curl
    curl -fsSL https://get.docker.com | sh
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y ca-certificates curl
    curl -fsSL https://get.docker.com | sh
  elif command -v yum >/dev/null 2>&1; then
    yum install -y ca-certificates curl
    curl -fsSL https://get.docker.com | sh
  else
    die "Unsupported Linux distribution. Install Docker, then rerun this script."
  fi

  start_docker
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

detect_prometheus() {
  case "$BUNDLED_PROMETHEUS" in
    true|false|auto) ;;
    *) die "D_AQUILA_BUNDLED_PROMETHEUS must be true, false, or auto." ;;
  esac

  for url in "$PROMETHEUS_URL" "http://localhost:9090" "http://127.0.0.1:9090"; do
    if curl -fsS "$url/-/ready" >/dev/null 2>&1; then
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

  if [ "$BUNDLED_PROMETHEUS" = "true" ]; then
    log "Bundled Prometheus is enabled and no existing Prometheus was detected at $PROMETHEUS_URL."
    return
  fi

  BUNDLED_PROMETHEUS="true"
  log "Prometheus is not running yet. Bundled Prometheus will be started at $PROMETHEUS_URL"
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
    log "NOTE: ordinary users cannot submit jobs, because the saved permissions do not allow it."
    log "      To allow it, add \"user\" to jobs.submit in the permission table of the settings screen."
  fi
}

# Rocky Linux closes every port but SSH by default. Opening one is up to the administrator.
check_firewall() {
  # Behind an HTTPS proxy the port stays closed on purpose.
  [ "${D_AQUILA_COOKIE_SECURE:-false}" != "true" ] || return 0
  command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1 || return 0
  firewall-cmd --query-port=8000/tcp >/dev/null 2>&1 && return 0
  log "NOTE: the firewall of this server keeps other computers away from port 8000. To let them in:"
  log "      sudo firewall-cmd --permanent --add-port=8000/tcp && sudo firewall-cmd --reload"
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
  check_user_permission
  check_firewall
  log "Installation complete."
  log "Open http://<login-node>:8000"
  log "Exporter report: $INSTALL_DIR/generated/exporters/install-report.txt"
}

main "$@"
