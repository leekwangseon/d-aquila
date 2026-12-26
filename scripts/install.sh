#!/usr/bin/env bash
set -euo pipefail

APP_NAME="D-aquila"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_DIR="${D_AQUILA_INSTALL_DIR:-/opt/d-aquila}"
OLD_ENV=""
# The way back from an update: the files and the settings of the installation that ran before it. Its image is d-aquila:before.
KEPT="$INSTALL_DIR/generated/backups/before-update"
UPDATING=""     # An update has begun, and what ran before it did answer.
STARTED_NEW=""  # The new container was started.
FORMER_IMAGE=""
OFFLINE=""
VERSION_LINE='^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9a-f]{7,40}( [0-9]{9,11})?( changed)?$'
DISK_TIMER="/etc/systemd/system/d-aquila-disks.timer"

# sudo looks in fewer places. Slurm built from source is usually in one of these.
export PATH="$PATH:/usr/local/bin:/opt/slurm/bin"

# Written to the settings only when this run sets them. The program has its own defaults.
OPTIONAL_SETTINGS="D_AQUILA_LOGIN_MAX_FAILURES D_AQUILA_LOGIN_BLOCK_MINUTES D_AQUILA_ADMIN_USERS D_AQUILA_ADMIN_GROUPS D_AQUILA_ONDEMAND_URL
  D_AQUILA_ENABLE_JUPYTER D_AQUILA_JUPYTER_SETUP D_AQUILA_JUPYTER_PORTS D_AQUILA_WATCH_DISKS D_AQUILA_HOST_SLURM_FALLBACK"

# What the previous install wrote down for a setting.
previous() {
  local line value=""
  while IFS= read -r line; do
    if [ "${line%%=*}" = "$1" ]; then
      value="${line#*=}"
    fi
  done <<< "$OLD_ENV"
  case "$value" in
    \"*\"|\'*\') value="${value:1:${#value}-2}" ;;
  esac
  printf '%s' "$value"
}

# An update keeps the settings of the previous install, unless this run sets them.
# How the exporters are installed, and the bundled Prometheus, are decided anew every time.
load_previous_settings() {
  local name
  SUBMIT_NOW="${D_AQUILA_ENABLE_SUBMIT:-}"  # What this run asks for.
  # The last run was cut off while it wrote the file, for example by a power failure.
  [ ! -s "$INSTALL_DIR/.env.whole" ] || mv -f "$INSTALL_DIR/.env.whole" "$INSTALL_DIR/.env" || true
  [ -f "$INSTALL_DIR/.env" ] || return 0
  OLD_ENV="$(tr -d '\r' < "$INSTALL_DIR/.env")"
  for name in D_AQUILA_PROMETHEUS_URL D_AQUILA_ENABLE_SUBMIT D_AQUILA_COMMAND_TIMEOUT D_AQUILA_AUTH_MODE \
    D_AQUILA_AUTH_SESSION_SECONDS D_AQUILA_COOKIE_SECURE D_AQUILA_HOME_DIR D_AQUILA_MAX_UPLOAD_GB; do
    [ -n "${!name:-}" ] || printf -v "$name" '%s' "$(previous "$name")"
  done
}
load_previous_settings

PROMETHEUS_URL="${D_AQUILA_PROMETHEUS_URL:-http://localhost:9090}"
PROMETHEUS_URL="${PROMETHEUS_URL%/}"
ENABLE_SUBMIT="${D_AQUILA_ENABLE_SUBMIT:-false}"
EXPORTER_MODE="${D_AQUILA_EXPORTER_MODE:-}"
BUNDLED_PROMETHEUS="${D_AQUILA_BUNDLED_PROMETHEUS:-auto}"
PROMETHEUS_BIND="${D_AQUILA_PROMETHEUS_BIND:-}"
MODE=""
OLD_MODE=""
BIND="${D_AQUILA_BIND:-}"
OLD_BIND=""
LOGIN="${D_AQUILA_LOGIN:-}"
COLLECT="${D_AQUILA_COLLECT:-}"
CHOICE=""
TLS=""  # self, own or nothing: whether the way to the browsers is encrypted, and with whose certificate.
TLS_PORT="8443"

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

# However this script ends: an update that did not get to its end is taken back.
leaving() {
  set +e
  if [ -n "$UPDATING" ]; then
    UPDATING=""
    trap '' INT HUP TERM PIPE
    undo_update
  fi
  tell_notes
}
trap leaving EXIT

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

# Asks a question. Each answer starts with the word that ends up in CHOICE. The first one is the default,
# also where there is no terminal and nobody could answer.
choose() {
  local question="$1" answer number option
  shift
  CHOICE="${1%% *}"
  [ -t 0 ] || return 0
  printf '\n%s\n' "$question"
  number=0
  for option in "$@"; do
    number=$((number + 1))
    printf '  %s) %s\n' "$number" "$option"
  done
  while printf '\nSelect / 선택 [1]: ' && read -r answer; do
    number=0
    for option in "$@"; do
      number=$((number + 1))
      case "${answer:-1}" in
        "$number"|"${option%% *}")
          CHOICE="${option%% *}"
          return 0
          ;;
      esac
    done
  done
  printf '\n'
  die "No answer. Nothing was changed."
}

# Only watching, or jobs, files and Jupyter as well.
choose_mode() {
  if [ -n "$OLD_ENV" ]; then
    OLD_MODE="$(previous D_AQUILA_MODE)"
    OLD_MODE="${OLD_MODE:-full}"  # Before there was a choice, everybody got everything.
  fi
  MODE="${D_AQUILA_MODE:-$OLD_MODE}"
  case "$MODE:${ENABLE_SUBMIT,,}" in
    :1|:true|:yes|:on) MODE="full" ;;  # Whoever asks for submitting jobs has chosen.
  esac
  if [ -z "$MODE" ]; then
    choose "What is D-aquila for here? / D-aquila를 어떻게 쓰나요?" \
      "monitor  Only watch. Slurm and the jobs of the users are left alone. / 관제만 합니다. Slurm과 사용자의 작업에는 손대지 않습니다." \
      "full     Submit jobs, open files and start Jupyter as well. / 작업 제출, 파일, Jupyter까지 웹에서 합니다."
    MODE="$CHOICE"
    [ -t 0 ] || log "No interactive terminal detected. D-aquila will only watch. For jobs, files and Jupyter: D_AQUILA_MODE=full"
  fi
  case "$MODE" in
    monitor|full) ;;
    *) die "D_AQUILA_MODE must be monitor or full, not $MODE." ;;
  esac

  case "$MODE:${SUBMIT_NOW,,}" in
    monitor:1|monitor:true|monitor:yes|monitor:on)
      note "D_AQUILA_ENABLE_SUBMIT changes nothing, because D-aquila only watches here. To submit jobs with it:" \
        "여기의 D-aquila는 관제만 하므로 D_AQUILA_ENABLE_SUBMIT은 효과가 없습니다. 작업을 제출하려면:" \
        "sudo D_AQUILA_MODE=full D_AQUILA_ENABLE_SUBMIT=true bash scripts/install.sh"
      ;;
  esac

  # The other mode has its own defaults.
  if [ "$MODE" = "$OLD_MODE" ]; then
    LOGIN="${LOGIN:-$(previous D_AQUILA_LOGIN)}"
    COLLECT="${COLLECT:-$(previous D_AQUILA_COLLECT)}"
    PROMETHEUS_BIND="${PROMETHEUS_BIND:-$(previous D_AQUILA_PROMETHEUS_BIND)}"
  elif [ "$OLD_MODE" = "full" ]; then
    note "D-aquila only watches now. Submitting jobs, files and Jupyter are switched off. Their settings and records are kept, and running jobs go on. To have them back:" \
      "이제 D-aquila는 관제만 합니다. 작업 제출, 파일, Jupyter는 꺼졌습니다. 설정과 기록은 그대로 있고, 실행 중인 작업도 계속됩니다. 다시 켜려면:" \
      "sudo D_AQUILA_MODE=full bash scripts/install.sh"
    [ ! -f "$INSTALL_DIR/docker-compose.override.yml" ] || \
      note "$INSTALL_DIR/docker-compose.override.yml is not read while D-aquila only watches. It is still there for later." \
        "D-aquila가 관제만 하는 동안에는 $INSTALL_DIR/docker-compose.override.yml 을 읽지 않습니다. 파일은 나중을 위해 그대로 둡니다."
  fi
}

# Does D-aquila answer nobody but programs on this server?
local_only() {
  case "$BIND" in
    127.*|::1) return 0 ;;
    *) return 1 ;;
  esac
}

every_address() {
  case "$BIND" in
    0.0.0.0|::) return 0 ;;
    *) return 1 ;;
  esac
}

# The addresses of this server and their network cards, beginning with the one it goes out with. Those of containers and
# virtual machines are left out: no other computer reaches them.
addresses() {
  local out
  out="$(ip -4 route show default 2>/dev/null | awk '{ for (i = 1; i < NF; i += 1) if ($i == "dev" && !found) { print $(i + 1); found = 1 } }' || true)"
  ip -4 -o addr show 2>/dev/null | awk -v out="$out" '
    $2 ~ /^(lo$|docker|br-|veth|virbr|cni|flannel|cali|podman)/ || $4 ~ /^(127|169\.254)\./ { next }
    { sub(/\/.*/, "", $4) }
    $2 == out { print $4, $2; next }
    { others = others $4 " " $2 "\n" }
    END { printf "%s", others }' || true
}

# Those at which D-aquila can be opened.
open_addresses() {
  local address card
  while read -r address card; do
    if every_address || [ "$BIND" = "$address" ]; then
      echo "$address $card"
    fi
  done < <(addresses)
}

# Does this server have the address? IPv6 can be written in many ways, so nothing is said about it.
has_address() {
  case "$1" in
    0.0.0.0|127.*|*:*) return 0 ;;
  esac
  command -v ip >/dev/null 2>&1 || return 0
  ip -4 -o addr show 2>/dev/null | awk -v one="$1" '{ sub(/\/.*/, "", $4) } $4 == one { found = 1 } END { exit !found }'
}

# With which address people open D-aquila. All of them work unless somebody chooses one, so that it can still be opened
# when the server gets another address, for example because it moves to where it will be used.
choose_address() {
  local address card options=() again=()
  while read -r address card; do
    options+=("$(printf '%-15s  Only this one (%s). / 이 IP로만 엽니다 (%s).' "$address" "$card" "$card")")
    again+=("sudo D_AQUILA_BIND=$address bash scripts/install.sh   # $card")
  done < <(addresses)

  if [ -n "$BIND" ] && [ "$BIND" = "$OLD_BIND" ] && ! has_address "$BIND"; then
    if [ ! -t 0 ]; then
      note "this server no longer has the address $BIND, with which D-aquila was opened. Say which one to use from now on:" \
        "D-aquila를 열던 IP $BIND 가 이 서버에 더 이상 없습니다. 이제 어느 IP로 열지 정하세요." \
        "sudo D_AQUILA_BIND=all bash scripts/install.sh   # every address / 모든 IP" ${again[@]+"${again[@]}"}
      die "Nothing was changed."
    fi
    printf '\n'
    log "This server no longer has the address $BIND, with which D-aquila was opened."
    log "D-aquila를 열던 IP $BIND 가 이 서버에 더 이상 없습니다."
    BIND=""
  fi
  if [ -z "$BIND" ]; then
    choose "With which address shall people open D-aquila? / 어느 IP로 D-aquila를 여나요?" \
      "all              Every address of this server, also after it changes. / 이 서버의 모든 IP. 나중에 IP가 바뀌어도 열립니다." \
      ${options[@]+"${options[@]}"} \
      "tunnel           None, only through an SSH tunnel to this server. / IP로는 열지 않고, SSH 터널로만 엽니다."
    BIND="$CHOICE"
  fi

  case "$BIND" in
    all) BIND="0.0.0.0" ;;
    tunnel) BIND="127.0.0.1" ;;
  esac
  if [[ ! "$BIND" =~ ^([0-9]{1,3}(\.[0-9]{1,3}){3}|[0-9a-fA-F:.]*:[0-9a-fA-F:.]*)$ ]] || ! has_address "$BIND"; then
    die "D_AQUILA_BIND must be all, tunnel, or an IP address of this server ($(addresses | awk '{ printf "%s%s", (NR > 1 ? ", " : ""), $1 }')), not $BIND."
  fi
}

# Who may open D-aquila, and with which address.
choose_access() {
  local login_off="" asked=""
  [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ] || login_off="yes"
  if [ -n "$OLD_ENV" ]; then
    OLD_BIND="$(previous D_AQUILA_BIND)"
    # What it was where nothing is written down.
    [ -n "$OLD_BIND" ] || case "$OLD_MODE" in full) OLD_BIND="0.0.0.0" ;; *) OLD_BIND="127.0.0.1" ;; esac
  fi
  BIND="${BIND:-$OLD_BIND}"
  if [ "$MODE" = "monitor" ] && [ -n "$login_off" ]; then
    BIND="${BIND:-127.0.0.1}"
  fi
  [ -n "$BIND" ] || asked="yes"
  choose_address

  if [ "$MODE" = "monitor" ]; then
    if [ -n "$asked" ] && [ -z "$LOGIN" ]; then
      choose "Who may sign in? / 누가 로그인할 수 있나요?" \
        "admins    Administrators of this server. / 이 서버의 관리자만 로그인합니다." \
        "everyone  Everybody with an account on this server. / 이 서버에 계정이 있는 모두가 로그인합니다."
      LOGIN="$CHOICE"
    fi
    LOGIN="${LOGIN:-admins}"
  fi
  case "$LOGIN" in
    ""|admins|everyone) ;;
    *) die "D_AQUILA_LOGIN must be admins or everyone, not $LOGIN." ;;
  esac
  if [ "$MODE" = "monitor" ] && [ -n "$login_off" ] && ! local_only; then
    die "Without a login, D-aquila may only listen on 127.0.0.1. Leave D_AQUILA_BIND out, or set D_AQUILA_AUTH_MODE=pam."
  fi
}

# Whether the way to the browsers is encrypted. An update keeps what was chosen. Whoever names one of the two ways leaves the other one.
choose_encryption() {
  local name value
  TLS="${D_AQUILA_TLS:-}"
  TLS="${TLS,,}"
  if [ -z "$TLS" ] && [ -n "${D_AQUILA_TLS_CERT:-}${D_AQUILA_TLS_KEY:-}" ]; then
    TLS="own"
  elif [ -z "$TLS" ]; then
    TLS="$(previous D_AQUILA_TLS)"
  fi
  case "$TLS" in
    ""|off) TLS="" D_AQUILA_TLS_CERT="" D_AQUILA_TLS_KEY=""; return 0 ;;
    self) D_AQUILA_TLS_CERT="" D_AQUILA_TLS_KEY="" ;;
    own) ;;
    *) die "D_AQUILA_TLS must be self or off, not $TLS. For a certificate that you have: D_AQUILA_TLS_CERT and D_AQUILA_TLS_KEY." ;;
  esac
  TLS_PORT="${D_AQUILA_TLS_PORT:-$(previous D_AQUILA_TLS_PORT)}"
  TLS_PORT="${TLS_PORT:-8443}"
  if [[ ! "$TLS_PORT" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$TLS_PORT" -gt 65535 ] || [ "$TLS_PORT" = 8000 ]; then
    die "D_AQUILA_TLS_PORT must be a port other than 8000, not $TLS_PORT."
  fi
  [ "$TLS" = "own" ] || return 0
  for name in D_AQUILA_TLS_CERT D_AQUILA_TLS_KEY; do
    value="${!name:-$(previous "$name")}"
    case "$value" in
      *\'*|*$'\n'*) die "$name must be one line without single quotes." ;;
      # One that was written down before may be gone. D-aquila has a copy, and says it on the screen.
      /*) [ -f "$value" ] || [ -z "${!name:-}" ] || die "$name: there is no file $value on this server. / 이 서버에 $value 파일이 없습니다." ;;
      *) die "$name must be the whole path of a file on this server, beginning with /. Both are needed: D_AQUILA_TLS_CERT and D_AQUILA_TLS_KEY." ;;
    esac
    printf -v "$name" '%s' "$value"
  done
}

# The groups whose members are administrators of D-aquila.
admin_groups() {
  local groups="${D_AQUILA_ADMIN_GROUPS:-$(previous D_AQUILA_ADMIN_GROUPS)}"
  [ "$MODE" = "full" ] || groups="${groups:-sudo}"
  echo "wheel ${groups//,/ }"
}

admin_users() {
  local users="${D_AQUILA_ADMIN_USERS:-$(previous D_AQUILA_ADMIN_USERS)}"
  echo "${users//,/ }"
}

# Whoever installs D-aquila shall be able to sign in, also when no group makes an administrator of them.
check_admin() {
  local name have
  [ "$LOGIN" = "admins" ] && [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ] || return 0
  [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ] || return 0
  [ -z "$(admin_users)" ] || return 0
  have=" $(id -nG "$SUDO_USER" 2>/dev/null || true) "
  for name in root $(admin_groups); do
    [[ "$have" != *" $name "* ]] || return 0
  done
  D_AQUILA_ADMIN_USERS="$SUDO_USER"
  note "$SUDO_USER is in no group of administrators, but installs D-aquila and may therefore sign in. Name the others in Settings, People and roles, or like this:" \
    "$SUDO_USER 계정은 관리자 그룹에 없지만, 설치하는 사람이므로 로그인할 수 있게 했습니다. 다른 관리자는 관리/설정의 '사람과 권한'에서 추가하거나 다음처럼 적으세요." \
    "sudo D_AQUILA_ADMIN_USERS=$SUDO_USER,<name> bash scripts/install.sh"
}

# Where D-aquila only watches, it reads the Prometheus that is there and leaves it alone. It starts its own, and looks after
# the lists of nodes, only when somebody wants that.
choose_collecting() {
  if [ "$MODE" = "full" ]; then
    COLLECT="true"
    return
  fi
  if [ -z "$COLLECT" ]; then
    if [ "$BUNDLED_PROMETHEUS" = "true" ] || own_prometheus; then
      COLLECT="true"
    elif [ -t 0 ] && command -v curl >/dev/null 2>&1 && ! find_prometheus; then
      choose "No Prometheus answers at $PROMETHEUS_URL. The graphs of nodes and GPUs come from one. Start one here? / $PROMETHEUS_URL 에 Prometheus가 없습니다. 노드와 GPU 그래프를 보려면 Prometheus가 있어야 합니다. 이 서버에 하나 켤까요?" \
        "yes  Start one that only this server reaches, and let D-aquila look after it. / 이 서버 안에서만 접속되는 Prometheus를 켜고 D-aquila가 관리합니다." \
        "no   Go on without. / Prometheus 없이 설치합니다."
      [ "$CHOICE" = "no" ] || COLLECT="true"
    fi
  fi
  case "${COLLECT,,}" in
    1|true|yes|on) COLLECT="true" ;;
    *) COLLECT="false" ;;
  esac
}

choose_exporter_mode() {
  EXPORTER_MODE="${1:-$EXPORTER_MODE}"
  case "$EXPORTER_MODE" in
    ""|plan|generate-scripts|deploy) ;;
    *) die "Unknown way to set up the exporters: $EXPORTER_MODE. Use plan, generate-scripts, or deploy." ;;
  esac
  if [ "$COLLECT" != "true" ]; then
    case "$EXPORTER_MODE" in
      ""|plan) EXPORTER_MODE="" ;;
      *) die "Where D-aquila only watches, it installs nothing on the nodes ($EXPORTER_MODE). If it shall collect by itself, add D_AQUILA_COLLECT=true." ;;
    esac
    return
  fi
  [ -z "$EXPORTER_MODE" ] || return 0
  choose "How shall the exporters get onto the nodes? / 노드에 exporter를 어떻게 설치하나요?" \
    "plan              Only list the nodes. Nothing is changed on them. / 노드 목록만 만듭니다. 노드는 바꾸지 않습니다." \
    "generate-scripts  Also write scripts to run on the nodes. / 노드에서 실행할 스크립트도 만듭니다." \
    "deploy            Install them on every node over SSH. / SSH로 모든 노드에 설치합니다."
  EXPORTER_MODE="$CHOICE"
  [ -t 0 ] || log "No interactive terminal detected. Using the safe way to set up the exporters: plan"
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
      "Docker에 필요한 커널 모듈(kernel-modules-extra)을 설치하지 못했습니다. 실행 중인 커널 $kernel 용은 오래되어 배포가 끝났을 수 있습니다. 최신 커널을 설치하고, 서버를 멈춰도 되는 시간에 다시 시작한 뒤 이 스크립트를 다시 실행하세요. 그 전에 GPU, InfiniBand, Lustre 드라이버가 새 커널을 지원하는지 확인하세요." \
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
  if docker info >/dev/null 2>&1; then
    need_compose
    return
  fi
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
  need_compose
}

# Some distributions keep it in a package of its own. Only at the start, before anything was changed, is it easy to go and get it.
need_compose() {
  docker compose version >/dev/null 2>&1 || command -v docker-compose >/dev/null 2>&1 ||
    die "Docker is here, but not Docker Compose, and D-aquila needs both. Install it, then run this script again: docker-compose-v2 with the Docker of Ubuntu, docker-compose-plugin with the one of docker.com. Nothing of D-aquila was changed." \
      "/ Docker는 있지만 Docker Compose가 없습니다. 설치한 뒤 이 스크립트를 다시 실행하세요. Ubuntu의 Docker에는 docker-compose-v2, docker.com의 Docker에는 docker-compose-plugin 패키지입니다. D-aquila는 아직 아무것도 바꾸지 않았습니다."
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

find_prometheus() {
  local url try end=$((SECONDS + 60))
  if own_prometheus; then
    # After a restart of the server it needs a while until it answers. That is no reason to go to another one.
    for try in $(seq 30); do
      is_prometheus "$PROMETHEUS_URL" && return 0
      [ "$try" != 1 ] || log "The bundled Prometheus does not answer yet. Waiting up to a minute."
      [ "$SECONDS" -lt "$end" ] || break
      sleep 2
    done
    return 1
  fi
  for url in "$PROMETHEUS_URL" "http://localhost:9090" "http://127.0.0.1:9090"; do
    if is_prometheus "$url"; then
      PROMETHEUS_URL="$url"
      return 0
    fi
  done
  return 1
}

# Is the Prometheus on this port the bundled one of an earlier installation? The first ones were started without an address. Then it is 9090, for every computer.
own_prometheus() {
  local how port here
  # One that cannot start because somebody else has its port begins again and again, and Docker calls that running.
  how="$(docker inspect -f '{{and .State.Running (not .State.Restarting)}} {{join .Args " "}}' d-aquila-prometheus 2>/dev/null)" || return 1
  port="$(prometheus_port)"
  here="--web\.listen-address=[^ ]*:$port( |\$)"
  case "$how" in
    "true "*--web.listen-address=*) [[ "$how" =~ $here ]] ;;
    "true "*) [ "$port" = 9090 ] ;;
    *) return 1 ;;
  esac
}

# It has no login, and earlier versions of the full installation let every computer in.
tell_closed_prometheus() {
  local how open="--web\.listen-address=(0\.0\.0\.0|\[::\])?:"
  [ "$MODE" = "full" ] && [ -z "$PROMETHEUS_BIND" ] || return 0
  how="$(docker inspect -f '{{join .Args " "}}' d-aquila-prometheus 2>/dev/null)" || return 0
  [[ "$how" != *--web.listen-address=* || "$how" =~ $open ]] || return 0
  note "the Prometheus of D-aquila has no login, so from now on only this server reaches it. D-aquila itself needs nothing else. If other programs on other computers ask it, open it again:" \
    "D-aquila의 Prometheus에는 로그인이 없어서, 이제 이 서버 안에서만 접속할 수 있게 합니다. D-aquila는 그대로 동작합니다. 다른 컴퓨터의 프로그램이 이 Prometheus를 읽고 있었다면 다시 여세요." \
    "sudo D_AQUILA_PROMETHEUS_BIND=0.0.0.0 bash scripts/install.sh"
}

detect_prometheus() {
  local port taken
  if find_prometheus; then
    if [ "$COLLECT" = "true" ] && [ "$BUNDLED_PROMETHEUS" != "false" ] && own_prometheus; then
      # Docker Compose starts it again only where something about it has to change.
      BUNDLED_PROMETHEUS="true"
      tell_closed_prometheus
      log "The bundled Prometheus is running at $PROMETHEUS_URL."
      return
    fi
    BUNDLED_PROMETHEUS="false"
    log "Detected existing Prometheus at $PROMETHEUS_URL. Bundled Prometheus will not be started."
    return
  fi

  if [ "$COLLECT" = "false" ]; then
    BUNDLED_PROMETHEUS="false"
    note "no Prometheus answers at $PROMETHEUS_URL. The graphs of nodes and GPUs stay empty until one does. If there is one elsewhere, name it. Or let D-aquila start its own:" \
      "$PROMETHEUS_URL 에서 응답하는 Prometheus가 없습니다. 응답할 때까지 노드와 GPU 그래프가 비어 있습니다. 다른 곳에 있으면 주소를 적고, 없으면 D-aquila가 직접 켜게 하세요." \
      "sudo D_AQUILA_PROMETHEUS_URL=http://<server>:9090 bash scripts/install.sh" \
      "sudo D_AQUILA_COLLECT=true bash scripts/install.sh"
    return
  fi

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
  if port_in_use "$port" && ! own_prometheus; then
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

check_settings() {
  local name
  for name in $OPTIONAL_SETTINGS; do
    case "${!name:-}" in
      *\'*|*$'\n'*) die "$name must be one line without single quotes." ;;
    esac
  done
  case "$BUNDLED_PROMETHEUS" in
    true|false|auto) ;;
    *) die "D_AQUILA_BUNDLED_PROMETHEUS must be true, false, or auto." ;;
  esac
  case "${D_AQUILA_OPEN_FIREWALL:-}" in
    ""|true|false) ;;
    *) die "D_AQUILA_OPEN_FIREWALL must be true or false." ;;
  esac
  if [ ! -f "$REPO_ROOT/docker-compose.yml" ] || [ ! -f "$REPO_ROOT/docker-compose.monitor.yml" ] || [ ! -f "$REPO_ROOT/Dockerfile" ]; then
    die "Could not find d-aquila project root. Run this script from a complete git clone."
  fi
}

preflight() {
  log "Running preflight checks."
  command -v curl >/dev/null 2>&1 || die "curl is required."

  if command -v squeue >/dev/null 2>&1; then
    log "Detected Slurm client on host."
  elif [ "$MODE" = "monitor" ]; then
    log "Slurm client not found on host. D-aquila uses the commands of this server. Without them it shows no jobs."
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

# A page that stayed open loads itself again after an update. One from before December 24, 2026 does not know how.
tell_open_pages() {
  [ -f "$INSTALL_DIR/index.html" ] || return 0
  grep -q 'data-page=' "$INSTALL_DIR/index.html" || note \
    "Pages that are open in a browser are still the old ones, also after signing in again. Load them again with F5." \
    "브라우저에 열어 둔 화면은 다시 로그인해도 예전 화면입니다. F5를 눌러 새로고침하세요."
}

# "2026-12-25 a304ab30 1766624000": day, number and time of the commit. From git, or from the file that GitHub filled in for an
# archive. Without either nobody knows it, and D-aquila says so.
write_version() {
  local line="" code=0 to="$1"
  if [ -e "$REPO_ROOT/.git" ] && command -v git >/dev/null 2>&1; then
    # With the folder named, git does not mind that it belongs to somebody else than root.
    line="$(git --git-dir="$REPO_ROOT/.git" log -1 --date=short --abbrev=8 --format='%cd %h %ct' 2>/dev/null || true)"
    (cd "$REPO_ROOT" && git --git-dir=.git --work-tree=. -c core.fileMode=false diff --quiet HEAD -- . ':(exclude)VERSION' ':(exclude)prometheus/prometheus.yml') >/dev/null 2>&1 || code=$?
    [ "$code" -ne 1 ] || line="$line changed"
  elif [ -f "$REPO_ROOT/VERSION" ]; then
    line="$(head -n 1 "$REPO_ROOT/VERSION" | tr -d '\r')"
  fi
  [[ "$line" =~ $VERSION_LINE ]] || line="unknown"
  printf '%s\n' "$line" > "$to/VERSION"
}

# The version in a folder, as the screens show it.
version_in() {
  local line="" day number more
  line="$(head -n 1 "$1/VERSION" 2>/dev/null || true)"
  [[ "$line" =~ $VERSION_LINE ]] || return 0
  read -r day number more <<< "$line"
  case "$more" in *changed) number="$number+" ;; esac
  printf '%s · %s' "$day" "$number"
}

# The image of what runs now, or nothing. Newer versions of Docker give the same program a new number whenever it is built again,
# and forget the old number while it still runs. Then one of the names leads to it.
running_image() {
  local image program name probe same
  image="$(docker inspect -f '{{.Image}}' d-aquila 2>/dev/null || true)"
  if [ -z "$image" ] || docker image inspect "$image" >/dev/null 2>&1; then
    printf '%s' "$image"
    return 0
  fi
  program="$(docker inspect -f '{{.ImageManifestDescriptor.Digest}}' d-aquila 2>/dev/null || true)"
  [ -n "$program" ] || return 0
  for name in d-aquila:before d-aquila:0.1; do
    # Only a container says which program an image has for this server. It is never started.
    probe="$(docker create --pull never "$name" 2>/dev/null || true)"
    [ -n "$probe" ] || continue
    same="$(docker inspect -f '{{.ImageManifestDescriptor.Digest}} {{.Image}}' "$probe" 2>/dev/null || true)"
    docker rm "$probe" >/dev/null 2>&1 || true
    if [ "${same%% *}" = "$program" ]; then
      printf '%s' "${same#* }"
      return 0
    fi
  done
}

# Before anything is exchanged: keep what runs now.
keep_running() {
  local image fresh="$KEPT.new" tries=3
  [ -f "$INSTALL_DIR/docker-compose.yml" ] && [ -f "$INSTALL_DIR/.env" ] && docker inspect d-aquila >/dev/null 2>&1 || return 0
  image="$(running_image)"
  if [ -z "$image" ]; then
    log "Docker does not have the image of the D-aquila that runs now any more. The update goes on, but there is no way back from it."
    log "지금 쓰는 D-aquila의 이미지가 Docker에 남아 있지 않습니다. 업데이트는 계속하지만, 이번에는 이전 버전으로 되돌릴 수 없습니다."
    return 0
  fi
  if [ -e "$KEPT/unfinished" ] && [ "$(cat "$KEPT/image" 2>/dev/null || true)" = "$image" ]; then
    # The last update was cut off. The files in the folder may be half new, but those that were kept then belong to what runs.
    log "The last update did not get to its end. What was kept before it is still the way back."
  else
    log "Keeping the D-aquila that runs now, to go back to it if the new one does not work."
    if ! (umask 077 && rm -rf "$fresh" && mkdir -p "$fresh/files" && copy_program "$INSTALL_DIR" "$fresh/files" && cp -p "$INSTALL_DIR/.env" "$fresh/files/.env" &&
      { [ ! -f "$INSTALL_DIR/docker-compose.override.yml" ] || cp -p "$INSTALL_DIR/docker-compose.override.yml" "$fresh/files/"; } &&
      { [ ! -f "$INSTALL_DIR/generated/d-aquila-config.json" ] || cp -p "$INSTALL_DIR/generated/d-aquila-config.json" "$fresh/"; } &&
      printf '%s\n' "$image" > "$fresh/image" && : > "$fresh/unfinished"); then
      rm -rf "$fresh"
      note "there is not enough room in $INSTALL_DIR to keep the version that runs now. Free some space, then run this script again. To see what is full: df -h $INSTALL_DIR" \
        "$INSTALL_DIR 에 지금 쓰는 버전을 보관할 자리가 없습니다. 공간을 비운 뒤 이 스크립트를 다시 실행하세요. 얼마나 찼는지 보려면: df -h $INSTALL_DIR"
      die "Stopped before the update. Nothing was changed."
    fi
    chmod 700 "$INSTALL_DIR/generated/backups"
    rm -rf "$KEPT"
    mv "$fresh" "$KEPT"
  fi
  FORMER_IMAGE="$(docker image inspect -f '{{.Id}}' d-aquila:before 2>/dev/null || true)"
  [ "$FORMER_IMAGE" != "$image" ] || FORMER_IMAGE=""  # After "--back" it is the one that runs.
  docker tag "$image" d-aquila:before || die "Docker could not keep the image that runs now. Nothing was changed."
  # Whatever was broken before gets no better by going back.
  until (BIND="${OLD_BIND:-$BIND}"; answers); do
    tries=$((tries - 1))
    [ "$tries" -gt 0 ] || return 0
    sleep 2
  done
  UPDATING="yes"
}

# The new one answers. What was kept stays for "--back".
update_worked() {
  UPDATING=""
  rm -f "$KEPT/unfinished" "$INSTALL_DIR/generated/update-failed.log"
  [ -z "$FORMER_IMAGE" ] || docker rmi "$FORMER_IMAGE" >/dev/null 2>&1 || true  # Docker refuses while something uses it.
}

# Puts the program from before the last update in place and starts it. The settings of the screens are left alone.
start_before() {
  local tries=60
  copy_program "$KEPT/files" "$INSTALL_DIR" && cp -p "$KEPT/files/.env" "$INSTALL_DIR/.env.new" && mv -f "$INSTALL_DIR/.env.new" "$INSTALL_DIR/.env" || return 1
  rm -f "$INSTALL_DIR/.env.whole"
  [ -f "$KEPT/files/VERSION" ] || rm -f "$INSTALL_DIR/VERSION"  # An older one does not know its version. It must not bear the name of the newer one.
  docker tag d-aquila:before d-aquila:0.1 || return 1
  OLD_ENV="$(tr -d '\r' < "$INSTALL_DIR/.env")"
  BIND="$(previous D_AQUILA_BIND)"
  BIND="${BIND:-127.0.0.1}"
  [ -n "$(previous D_AQUILA_BIND)" ] || [ "$(previous D_AQUILA_MODE)" = "monitor" ] || BIND="0.0.0.0"
  if [ "$(docker inspect -f '{{.State.Running}}' d-aquila-prometheus 2>/dev/null || true)" = "true" ]; then
    COMPOSE_PROFILES=bundled-prometheus run_compose up -d --no-build || return 1
  else
    run_compose up -d --no-build d-aquila || return 1
  fi
  until answers; do
    tries=$((tries - 1))
    [ "$tries" -gt 0 ] || return 1
    sleep 2
  done
  rm -f "$KEPT/unfinished"
}

# After an update that failed, or that somebody stopped.
undo_update() {
  local reason="$INSTALL_DIR/generated/update-failed.log" why why_ko
  why="What Docker said about it stands above."
  why_ko="이유는 위쪽의 Docker 메시지에 나와 있습니다."
  log "The update did not work. Going back to the D-aquila that ran before."
  log "업데이트가 되지 않아 전에 쓰던 D-aquila로 돌아갑니다."
  if [ -n "$STARTED_NEW" ]; then
    (umask 077; docker logs --tail 500 d-aquila > "$reason" 2>&1)
    why="What the new one wrote before it was taken away: $reason"
    why_ko="새 버전이 멈추기 전에 남긴 기록: $reason"
    # Nobody could change a setting in it. But it may have written the file anew, in its own way.
    [ ! -f "$KEPT/d-aquila-config.json" ] || { cp -p "$KEPT/d-aquila-config.json" "$INSTALL_DIR/generated/.config.back" && mv -f "$INSTALL_DIR/generated/.config.back" "$INSTALL_DIR/generated/d-aquila-config.json"; }
  fi
  if start_before; then
    note "the update did not work, so the D-aquila from before runs again ($(version_in "$KEPT/files" | grep . || echo "version not known")). Settings and records are as they were. $why" \
      "업데이트가 되지 않아서 전에 쓰던 D-aquila가 다시 돌고 있습니다($(version_in "$KEPT/files" | grep . || echo "버전을 알 수 없음")). 설정과 기록은 그대로입니다. $why_ko" \
      ${STARTED_NEW:+"sudo tail -n 40 $reason"}
  else
    note "the update did not work, and the D-aquila from before could not be started either. $why To try again:" \
      "업데이트가 되지 않았고, 전에 쓰던 D-aquila도 켜지 못했습니다. $why_ko 다시 해 보려면:" \
      "sudo bash scripts/install.sh --back" "sudo docker logs --tail 50 d-aquila"
  fi
}

# "--back": somebody does not want the new version after all.
go_back() {
  local now
  if [ ! -f "$KEPT/image" ] || [ ! -f "$KEPT/files/docker-compose.yml" ] || ! docker image inspect d-aquila:before >/dev/null 2>&1; then
    die "There is nothing to go back to. The version from before is kept at each update from now on. / 돌아갈 버전이 없습니다. 이제부터 업데이트할 때마다 이전 버전을 보관합니다."
  fi
  now="$(version_in "$INSTALL_DIR")"
  # An older version drops the settings that it does not know as soon as somebody saves something.
  [ ! -f "$INSTALL_DIR/generated/d-aquila-config.json" ] || cp -p "$INSTALL_DIR/generated/d-aquila-config.json" "$KEPT/config-of-the-newer.json"
  start_before || {
    note "the version from before was put in place, but it does not answer. Its log says why:" "이전 버전으로 되돌렸지만 응답하지 않습니다. 이유는 로그에 있습니다." "docker logs --tail 50 d-aquila"
    die "D-aquila does not answer at $(own_address)."
  }
  log "D-aquila $(version_in "$INSTALL_DIR" | grep . || echo "from before the last update") runs again${now:+ (it was $now)}. Settings and records are kept."
  log "마지막 업데이트 전의 D-aquila가 다시 돌고 있습니다. 설정과 기록은 그대로입니다."
  log "To update again / 다시 업데이트하려면: sudo bash scripts/install.sh"
}

# "--restore FILE": bring back a copy of everything that D-aquila knows. The program checks it and exchanges the files when it starts again.
restore() {
  local file="$1" said word made="" version="" before="" left_out="" tries=60
  [ -n "$file" ] || die "Name the file: sudo bash scripts/install.sh --restore FILE.tar.gz"
  [ -e "$file" ] || [[ "$file" == */* ]] || [ ! -f "$INSTALL_DIR/generated/backups/$file" ] || file="$INSTALL_DIR/generated/backups/$file"
  [ -f "$file" ] && [ -r "$file" ] || die "There is no file $file. / 파일이 없습니다: $file"
  if [ ! -f "$INSTALL_DIR/.env" ] || ! docker inspect d-aquila >/dev/null 2>&1; then
    die "D-aquila is not installed on this server yet. Install it first, then bring back the copy. / 먼저 이 서버에 D-aquila를 설치한 뒤 되살리세요: sudo bash scripts/install.sh"
  fi
  docker run --rm --network none --entrypoint test d-aquila:0.1 -f backend/keeping.py ||
    die "The D-aquila on this server is too old for this. Update it first. / 이 서버의 D-aquila가 오래되어 되살릴 수 없습니다. 먼저 업데이트하세요: sudo bash scripts/install.sh"
  log "Checking the copy. Nothing is changed until it is known to be whole."
  if ! said="$(docker run --rm -i --network none -v "$INSTALL_DIR/generated:/app/generated" -v /:/host:ro d-aquila:0.1 python -m backend.keeping take < "$file" 2>&1)"; then
    printf '%s\n' "$said" | tail -n 2 | while read -r word; do log "$word"; done
    die "The copy was not brought back. Nothing was changed. / 되살리지 않았습니다. 바뀐 것은 없습니다."
  fi
  while IFS='=' read -r word said; do
    case "$word" in made|version|before|left_out) printf -v "$word" '%s' "$said" ;; esac
  done <<< "$said"
  made="${made:0:10} ${made:11:5}"
  log "The copy is whole (made $made${version:+ by D-aquila $version}). Starting D-aquila with it."
  BIND="$(previous D_AQUILA_BIND)"
  BIND="${BIND:-127.0.0.1}"
  docker restart d-aquila >/dev/null || run_compose up -d --no-build d-aquila
  sleep 1
  until [ ! -e "$INSTALL_DIR/generated/.restore/go" ] && answers; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
      note "D-aquila does not answer with this copy. Its log says why. What was there before is kept as a copy, too:" \
        "이 사본으로는 D-aquila가 응답하지 않습니다. 이유는 로그에 있습니다. 되살리기 전의 내용도 사본으로 있습니다." \
        "docker logs --tail 50 d-aquila" "sudo bash scripts/install.sh --restore $before"
      die "D-aquila does not answer at $(own_address)."
    fi
    sleep 2
  done
  [ -z "$left_out" ] || log "Not in the copy, because it could not be read when the copy was made: $left_out"
  log "D-aquila runs with the copy of $made. Everybody has to sign in again."
  log "사본($made)으로 되살렸습니다. 모두 다시 로그인해야 합니다."
  log "How it was before / 되살리기 전으로 돌아가려면: sudo bash scripts/install.sh --restore $before"
}

# The program without what belongs to this one installation.
copy_program() {
  (cd "$1" && tar --exclude ./.git --exclude ./.agents --exclude ./.venv --exclude ./generated --exclude ./docker-compose.override.yml --exclude './.env*' --exclude ./images.tar.gz -cf - .) | tar -C "$2" -xf -
}

# "--pack FILE", where there is internet: everything that an installation needs, for a server without.
pack() {
  local file="${1:-$PWD/d-aquila-offline.tar}" work prometheus
  docker info >/dev/null 2>&1 || die "Docker has to run on this computer. / 이 컴퓨터에 Docker가 켜져 있어야 합니다."
  work="$(mktemp -d)"
  mkdir "$work/d-aquila"
  copy_program "$REPO_ROOT" "$work/d-aquila"
  write_version "$work/d-aquila"
  docker build -t d-aquila:offline "$work/d-aquila"
  prometheus="$(awk '$1 == "image:" && $2 ~ /^prom\// { print $2; exit }' "$REPO_ROOT/docker-compose.yml")"
  docker pull "$prometheus"
  docker save d-aquila:offline "$prometheus" | gzip > "$work/d-aquila/images.tar.gz"
  tar -C "$work" -cf "$file" d-aquila
  rm -rf "$work"
  log "Ready / 다 만들었습니다: $file ($(du -h "$file" | cut -f1), $(uname -m))"
  log "On the server without internet / 인터넷이 없는 서버에서:"
  log "      tar -xf $(basename "$file") && cd d-aquila && sudo bash scripts/install.sh --offline"
}

# "--offline": the images come with the files.
load_images() {
  [ -n "$OFFLINE" ] || return 0
  log "Loading the images that came with the files."
  docker load -i "$REPO_ROOT/images.tar.gz"
  docker tag d-aquila:offline d-aquila:0.1
}

install_files() {
  tell_open_pages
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
      --exclude /images.tar.gz \
      "$REPO_ROOT/" "$INSTALL_DIR/"
  else
    (cd "$REPO_ROOT" && tar \
        --exclude .git \
        --exclude .agents \
        --exclude .venv \
        --exclude ./generated \
        --exclude ./docker-compose.override.yml \
        --exclude ./.env \
        --exclude ./images.tar.gz \
        -cf - .) | tar -C "$INSTALL_DIR" -xf -
  fi
  sed -i "s/localhost:9090/localhost:$(prometheus_port)/" "$INSTALL_DIR/prometheus/prometheus.yml"
  # Prometheus runs as another user than root. Where new files are for root alone, it could not read these.
  chmod a+r "$INSTALL_DIR/prometheus/prometheus.yml"
  chmod a+rx "$INSTALL_DIR/generated/prometheus/file_sd"
  write_version "$INSTALL_DIR"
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

# What Docker Compose reads instead of docker-compose.yml where D-aquila only watches.
monitor_files() {
  printf 'docker-compose.monitor.yml'
  if [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ] && grep -qsE '^[^#]*pam_faillock' /etc/pam.d/*; then
    printf ':docker-compose.faillock.yml'
  fi
}

write_env() {
  local line name value
  mkdir -p "$INSTALL_DIR/generated"
  ! address_is_new || : > "$INSTALL_DIR/generated/new-address"
  # Whole until the new one is.
  [ ! -s "$INSTALL_DIR/.env" ] || { cp -p "$INSTALL_DIR/.env" "$INSTALL_DIR/.env.part" && mv -f "$INSTALL_DIR/.env.part" "$INSTALL_DIR/.env.whole"; }
  cat > "$INSTALL_DIR/.env" <<EOF
D_AQUILA_MODE=$MODE
D_AQUILA_PROMETHEUS_URL=$PROMETHEUS_URL
D_AQUILA_PROMETHEUS_PORT=$(prometheus_port)
D_AQUILA_COMMAND_TIMEOUT=${D_AQUILA_COMMAND_TIMEOUT:-10}
D_AQUILA_AUTH_MODE=${D_AQUILA_AUTH_MODE:-pam}
D_AQUILA_AUTH_SESSION_SECONDS=${D_AQUILA_AUTH_SESSION_SECONDS:-28800}
D_AQUILA_COOKIE_SECURE=${D_AQUILA_COOKIE_SECURE:-false}
D_AQUILA_BUNDLED_PROMETHEUS=$BUNDLED_PROMETHEUS
EOF
  if [ "$MODE" = "monitor" ]; then
    cat >> "$INSTALL_DIR/.env" <<EOF
COMPOSE_FILE=$(monitor_files)
D_AQUILA_COLLECT=$COLLECT
EOF
    PROMETHEUS_BIND="${PROMETHEUS_BIND:-127.0.0.1}"
  else
    cat >> "$INSTALL_DIR/.env" <<EOF
D_AQUILA_ENABLE_SUBMIT=$ENABLE_SUBMIT
D_AQUILA_HOME_DIR=${D_AQUILA_HOME_DIR:-/home}
D_AQUILA_HOME_PROPAGATION=$(home_propagation)
D_AQUILA_MAX_UPLOAD_GB=${D_AQUILA_MAX_UPLOAD_GB:-10}
EOF
  fi
  [ -z "$BIND" ] || printf 'D_AQUILA_BIND=%s\n' "$BIND" >> "$INSTALL_DIR/.env"
  # All four, or the lines of the way that was chosen before would come back below.
  [ -z "$TLS$(previous D_AQUILA_TLS)" ] || printf "D_AQUILA_TLS=%s\nD_AQUILA_TLS_PORT=%s\nD_AQUILA_TLS_CERT='%s'\nD_AQUILA_TLS_KEY='%s'\n" \
    "${TLS:-off}" "$TLS_PORT" "${D_AQUILA_TLS_CERT:-}" "${D_AQUILA_TLS_KEY:-}" >> "$INSTALL_DIR/.env"
  [ -z "$LOGIN" ] || printf 'D_AQUILA_LOGIN=%s\n' "$LOGIN" >> "$INSTALL_DIR/.env"
  [ -z "$PROMETHEUS_BIND" ] || printf 'D_AQUILA_PROMETHEUS_BIND=%s\n' "$PROMETHEUS_BIND" >> "$INSTALL_DIR/.env"
  [ -z "$EXPORTER_MODE" ] || printf 'D_AQUILA_EXPORTER_MODE=%s\n' "$EXPORTER_MODE" >> "$INSTALL_DIR/.env"
  for name in $OPTIONAL_SETTINGS; do
    value="${!name:-}"
    [ -z "$value" ] || printf "%s='%s'\n" "$name" "$value" >> "$INSTALL_DIR/.env"
  done
  # Lines an administrator added by hand, such as D_AQUILA_SITE_NAME, and what the other mode will need again.
  while IFS= read -r line; do
    name="${line%%=*}"
    [ -n "$line" ] || continue
    case "$MODE:$name" in
      "$OLD_MODE":*) ;;
      *:COMPOSE_FILE|*:D_AQUILA_BIND|*:D_AQUILA_LOGIN|*:D_AQUILA_COLLECT|*:D_AQUILA_PROMETHEUS_BIND) continue ;;
    esac
    grep -q "^$name=" "$INSTALL_DIR/.env" || printf '%s\n' "$line" >> "$INSTALL_DIR/.env"
  done <<< "$OLD_ENV"
  rm -f "$INSTALL_DIR/.env.whole"
}

setup_exporters() {
  log "Preparing exporter setup in '$EXPORTER_MODE' mode."
  cd "$INSTALL_DIR"
  chmod +x scripts/setup-exporters.sh || true
  scripts/setup-exporters.sh "$EXPORTER_MODE"
}

# Which disk of this server is broken, only its administrator can read. A timer writes it down once a minute, and D-aquila shows it.
watch_own_disks() {
  local wanted="${D_AQUILA_WATCH_DISKS:-$(previous D_AQUILA_WATCH_DISKS)}" had=""
  [ -d /run/systemd/system ] || return 0
  [ ! -e "$DISK_TIMER" ] || had="yes"
  case "${wanted,,}" in
    ""|1|true|yes|on) ;;
    *)
      [ -z "$had" ] || D_AQUILA_WATCH_DISKS=false bash "$INSTALL_DIR/scripts/setup-exporters.sh" disks >/dev/null 2>&1 || true
      return 0
      ;;
  esac
  # Without Python 3 there is no timer, and that is no failure of the script.
  if ! D_AQUILA_WATCH_DISKS=true bash "$INSTALL_DIR/scripts/setup-exporters.sh" disks >/dev/null 2>&1 || [ ! -e "$DISK_TIMER" ]; then
    note "The disks of this server are not watched. To see why: sudo bash $INSTALL_DIR/scripts/setup-exporters.sh disks" \
      "이 서버의 디스크 상태는 볼 수 없습니다. 이유를 보려면: sudo bash $INSTALL_DIR/scripts/setup-exporters.sh disks"
  elif [ -z "$had" ]; then
    note "a timer (d-aquila-disks.timer) looks at the disks of this server once a minute from now on, so that D-aquila can tell which one is broken. It only reads. To do without it:" \
      "이제부터 타이머(d-aquila-disks.timer)가 이 서버의 디스크 상태를 1분마다 읽습니다. 고장 난 디스크를 알려 주는 데 쓰고, 읽기만 합니다. 쓰지 않으려면:" \
      "sudo D_AQUILA_WATCH_DISKS=false bash scripts/install.sh"
  fi
}

# Docker Compose for the installed D-aquila.
run_compose() {
  local compose name
  compose="$(compose_cmd)"
  (
    cd "$INSTALL_DIR"
    # Docker Compose prefers what this run was started with to what .env says, and only there D_AQUILA_BIND=all has become an address.
    while IFS='=' read -r name _; do
      [[ ! "$name" =~ ^(COMPOSE_FILE|D_AQUILA_[A-Z_]+)$ ]] || unset "$name"
    done < .env
    $compose "$@"
  )
}

# Prometheus 2 does not start with a setting that only 3 knows. Somebody may have named one in docker-compose.override.yml.
fit_prometheus() {
  local image
  image="$(COMPOSE_PROFILES=bundled-prometheus run_compose config 2>/dev/null | awk '$1 == "image:" && $2 ~ /prometheus/ { print $2 }' || true)"
  case "$image" in
    *:v2.*|*:2.*) sed -i '/fallback_scrape_protocol:/d' "$INSTALL_DIR/prometheus/prometheus.yml" ;;
  esac
}

start_app() {
  local build="--build"
  [ -z "$OFFLINE" ] || build="--no-build"
  log "Building and starting d-aquila."
  if [ "$BUNDLED_PROMETHEUS" = "true" ]; then
    fit_prometheus
    COMPOSE_PROFILES=bundled-prometheus run_compose up -d "$build"
  else
    run_compose up -d "$build" d-aquila
  fi
  STARTED_NEW="yes"
}

# Where D-aquila listens. An IPv6 address needs brackets when a port follows.
bound_to() {
  case "$BIND" in
    *:*) echo "[$BIND]:8000" ;;
    *) echo "$BIND:8000" ;;
  esac
}

# The address at which D-aquila answers this server itself.
own_address() {
  case "$BIND" in
    ""|0.0.0.0|::|127.0.0.1|::1) echo "http://localhost:8000" ;;
    *) echo "http://$(bound_to)" ;;
  esac
}

answers() {
  curl -fsS --noproxy '*' -m 5 "$(own_address)/api/health" >/dev/null 2>&1
}

# Does the encrypted port answer? D-aquila goes on without encryption when something is wrong with the certificate, and its log says what.
check_encryption() {
  local address reason
  [ -n "$TLS" ] || return 0
  address="$(own_address)"
  address="https://${address#http://}"
  # Nobody has made its authority known to this server.
  if curl -kfsS --noproxy '*' -m 10 "${address%:8000}:$TLS_PORT/api/health" >/dev/null 2>&1; then
    return 0
  fi
  reason="$(docker logs --tail 200 d-aquila 2>&1 | sed -n 's/.*HTTPS is off: //p' | tail -n 1 || true)"
  TLS=""  # It is not said below that it opens there.
  note "HTTPS could not be switched on, so D-aquila answers without encryption, and passwords can be read on the way. ${reason:-See: docker logs --tail 50 d-aquila}" \
    "HTTPS를 켜지 못했습니다. D-aquila는 암호화 없이 켜졌고, 로그인 비밀번호가 암호화되지 않은 채 오갑니다. 이유는 관리/설정의 '접속 암호화'에 나와 있습니다. 고친 뒤 다시 켜세요." \
    "sudo docker restart d-aquila"
}

# Do D-aquila and Slurm answer? Otherwise empty screens would be the first sign that something is wrong.
check_answers() {
  local tries=60 answer
  until answer="$(curl -fsS --noproxy '*' -m 5 "$(own_address)/api/health" 2>/dev/null)"; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
      note "D-aquila was started, but it does not answer. Its log says why:" "D-aquila를 시작했지만 응답하지 않습니다. 이유는 로그에 있습니다." "docker logs --tail 50 d-aquila"
      die "D-aquila does not answer at $(own_address)."
    fi
    sleep 2
  done
  if [[ "$answer" != *"\"prometheus_url\":\"$PROMETHEUS_URL\""* ]]; then
    note "another address of Prometheus was saved in Settings, Connections, and D-aquila uses that one. If the graphs stay empty, change it there to $PROMETHEUS_URL" \
      "관리/설정의 '연결'에 저장된 다른 Prometheus 주소를 쓰고 있습니다. 그래프가 비어 있으면 거기에서 $PROMETHEUS_URL 로 바꾸세요."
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

# Without its Prometheus the graphs would stay empty without a word here.
check_prometheus() {
  local tries=30
  [ "$BUNDLED_PROMETHEUS" = "true" ] || return 0
  until is_prometheus "$PROMETHEUS_URL"; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
      note "the Prometheus of D-aquila does not answer yet. After an update it may need some minutes to read its records. The graphs stay empty until then. Its log says more:" \
        "D-aquila의 Prometheus가 아직 응답하지 않습니다. 업데이트한 뒤에는 기록을 읽느라 몇 분 걸릴 수 있습니다. 그때까지 그래프가 비어 있습니다. 자세한 내용은 로그에 있습니다." \
        "sudo docker logs --tail 50 d-aquila-prometheus"
      return 0
    fi
    sleep 2
  done
}

# Permissions saved by an older version stay as they were, so say it when that shuts people out.
check_user_permission() {
  local code=0
  [ "$MODE" = "full" ] && [ -f "$INSTALL_DIR/generated/d-aquila-config.json" ] || return 0
  docker exec d-aquila python -c '
import json, sys
model = json.load(open("/app/generated/d-aquila-config.json")).get("access_model") or {}
roles = (model.get("permissions") or {}).get("jobs.submit", ["user"])
sys.exit(0 if "user" in roles else 3)
' >/dev/null 2>&1 || code=$?
  if [ "$code" -eq 3 ]; then
    note "ordinary users cannot submit jobs, because the saved permissions do not allow it. To allow it, open Settings, People and roles, 'Change what each role may do', and tick 'Submit jobs' for other accounts." \
      "저장된 권한 때문에 일반 사용자는 작업을 제출할 수 없습니다. 허용하려면 관리/설정의 '사람과 권한'에서 '역할마다 할 수 있는 일 바꾸기'를 열고 '그 밖의 계정'의 '작업 제출하기'를 켜세요."
  fi
}

# Was the address chosen in this run, or in one that did not get to its end?
address_is_new() {
  [ "$BIND" != "$OLD_BIND" ] || [ -e "$INSTALL_DIR/generated/new-address" ]
}

# The zones of firewalld that decide who reaches D-aquila.
firewall_zones() {
  local card zones="" usual
  usual="$(firewall-cmd --get-default-zone 2>/dev/null || true)"
  # A network card that is connected later belongs to the default zone.
  ! every_address || zones="$usual"
  while read -r _ card; do
    zones="$zones $(firewall-cmd --get-zone-of-interface="$card" 2>/dev/null || echo "$usual")"
  done < <(open_addresses)
  [ -n "${zones// /}" ] || zones="$usual"
  printf '%s\n' $zones | sort -u
}

# Rocky Linux closes every port but SSH, and on Ubuntu somebody may have switched ufw on. The port is opened together with a new
# address, the one for HTTPS together with the encryption. An update opens nothing: somebody may have closed it on purpose since then.
open_firewall() {
  # Behind an HTTPS proxy the port stays closed on purpose.
  [ "${D_AQUILA_COOKIE_SECURE:-false}" != "true" ] && ! local_only || return 0
  open_port 8000
  [ -z "$TLS" ] || open_port "$TLS_PORT"
}

port_is_new() {
  address_is_new && return 0
  [ "$1" != 8000 ] || return 1
  case "$(previous D_AQUILA_TLS)" in
    self|own) [ "$(previous D_AQUILA_TLS_PORT)" != "$1" ] ;;
  esac
}

open_port() {
  local port="$1" wanted="${D_AQUILA_OPEN_FIREWALL:-}" kind="" where="" zone rules opened=() closed=() undo=() todo=()
  if [ -z "$wanted" ] && port_is_new "$port" && [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ]; then
    wanted="true"
  fi

  if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    kind="firewalld"
    rules="$(firewall_opens)"
    for zone in $(firewall_zones); do
      [ "$(firewall-cmd --permanent --zone="$zone" --get-target 2>/dev/null || true)" != "ACCEPT" ] || continue
      ! grep -qE "^$zone: .*(^|[^0-9])$port([^0-9]|\$)" <<< "$rules" || continue
      # Both at once, because reading the files again would drop what others opened without saving it.
      if [ "$wanted" = "true" ] && firewall-cmd --permanent --zone="$zone" --add-port="$port/tcp" >/dev/null 2>&1 &&
        firewall-cmd --zone="$zone" --add-port="$port/tcp" >/dev/null 2>&1; then
        opened+=("$zone")
        undo+=("sudo firewall-cmd --permanent --zone=$zone --remove-port=$port/tcp && sudo firewall-cmd --zone=$zone --remove-port=$port/tcp")
      else
        closed+=("$zone")
        todo+=("sudo firewall-cmd --permanent --zone=$zone --add-port=$port/tcp && sudo firewall-cmd --zone=$zone --add-port=$port/tcp")
      fi
    done
  elif rules="$(LC_ALL=C ufw status 2>/dev/null)" && [[ "$rules" == *"Status: active"* ]]; then
    kind="ufw"
    if ! grep -qE "(^|[^0-9])$port([^0-9]|\$)" <<< "$rules"; then
      if [ "$wanted" = "true" ] && ufw allow "$port/tcp" >/dev/null 2>&1; then
        opened=("ufw") undo=("sudo ufw delete allow $port/tcp")
      else
        closed=("ufw") todo=("sudo ufw allow $port/tcp")
      fi
    fi
  else
    rules="$(nft list ruleset 2>/dev/null || true; iptables -S INPUT 2>/dev/null || true)"
    if grep -qE 'hook input .*policy drop|^-P INPUT DROP|^-A INPUT -j (DROP|REJECT)' <<< "$rules" && ! grep -qE "(^|[^0-9])$port([^0-9]|\$)" <<< "$rules"; then
      note "this server has firewall rules of its own (nftables or iptables). D-aquila leaves them alone. To let other computers in, open TCP port $port where these rules are kept." \
        "이 서버에는 직접 만든 방화벽 규칙(nftables 또는 iptables)이 있습니다. D-aquila는 그 규칙을 바꾸지 않습니다. 다른 PC에서 열려면 그 규칙을 두는 곳에서 TCP $port 포트를 여세요."
    fi
  fi

  if [ "${#opened[@]}" -gt 0 ]; then
    [ "$kind" = "ufw" ] && where="ufw" || where="firewalld, zone ${opened[*]}"
    note "port $port was opened in the firewall of this server ($where), so that other computers reach D-aquila. To close it again:" \
      "다른 PC에서 D-aquila를 열 수 있게 이 서버의 방화벽($where)에서 $port 포트를 열었습니다. 다시 닫으려면:" "${undo[@]}"
  fi
  if [ "${#closed[@]}" -gt 0 ]; then
    [ "$kind" = "ufw" ] && where="ufw" || where="firewalld, zone ${closed[*]}"
    note "the firewall of this server ($where) keeps other computers away from port $port. To let them in:" \
      "이 서버의 방화벽($where) 때문에 다른 PC에서 $port 포트에 접속할 수 없습니다. 열려면 다음을 실행하세요." "${todo[@]}"
  fi
}

# An address from the internet is more than most people want for a page with a login and without encryption.
check_public_address() {
  local address found=""
  address_is_new && [ -z "$TLS" ] && [ "${D_AQUILA_COOKIE_SECURE:-false}" != "true" ] || return 0
  while read -r address _; do
    overlaps_any "$address" 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 || found="$found $address"
  done < <(open_addresses)
  [ -z "$found" ] || note "this server has a public address:$found. If no other firewall is in front of it, everybody on the internet can reach the login page, and passwords travel without encryption. Switch HTTPS on, or open D-aquila with an inner address or an SSH tunnel only:" \
    "이 서버에는 공인 IP가 있습니다:$found. 앞에 다른 방화벽이 없으면 인터넷에서 누구나 로그인 화면을 열 수 있고, 비밀번호가 암호화되지 않은 채 오갑니다. HTTPS를 켜거나, 내부 IP 하나로만 또는 SSH 터널로만 여세요." \
    "sudo D_AQUILA_TLS=self bash scripts/install.sh   # HTTPS" \
    "sudo D_AQUILA_BIND=<inner address / 내부 IP> bash scripts/install.sh" \
    "sudo D_AQUILA_BIND=tunnel bash scripts/install.sh"
}

# How to open D-aquila, and as whom.
say_how_to_open() {
  local name address card some="" who="root" ko="root"
  if local_only && [ -n "$TLS" ]; then
    address="$(bound_to)"
    log "D-aquila answers on this server only. Run this on your own computer, then open https://localhost:$TLS_PORT there:"
    log "D-aquila는 이 서버에서만 열립니다. 내 PC에서 다음을 실행한 뒤 https://localhost:$TLS_PORT 를 여세요."
    log "      ssh -L $TLS_PORT:${address%:8000}:$TLS_PORT <account>@<this server>"
  elif local_only; then
    log "D-aquila answers on this server only. Run this on your own computer, then open http://localhost:8000 there:"
    log "D-aquila는 이 서버에서만 열립니다. 내 PC에서 다음을 실행한 뒤 http://localhost:8000 을 여세요."
    log "      ssh -L 8000:$(bound_to) <account>@<this server>"
    if [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ]; then
      log "To open it on other computers without that, let it answer on every address:"
      log "이렇게 하지 않고 다른 PC에서 바로 열려면 모든 IP로 여세요."
      log "      sudo D_AQUILA_BIND=all bash scripts/install.sh"
    fi
  else
    while read -r address card; do
      [ -n "$TLS" ] && log "Open https://$address:$TLS_PORT ($card)" || log "Open http://$address:8000 ($card)"
      some="yes"
    done < <(open_addresses)
    address="$(own_address)"
    [ -z "$TLS" ] || address="$(sed "s#^http:#https:#; s#:8000\$#:$TLS_PORT#" <<< "$address")"
    [ -n "$some" ] || log "Open $address"
    if every_address; then
      log "When this server gets another address, open D-aquila with the new one. Nothing has to be installed again."
      log "서버의 IP가 바뀌면 새 IP로 여세요. 다시 설치하지 않아도 됩니다."
    fi
  fi
  if [ -n "$TLS" ]; then
    log "Whoever opens http://...:8000 is sent there. Clusters that are connected go on sending to port 8000."
    log "http://...:8000 으로 열어도 그 주소로 넘어갑니다. 연결된 클러스터는 계속 8000 포트로 소식을 보냅니다."
  fi
  if [ "$TLS" = "self" ]; then
    log "The browser warns at first, because it does not know a certificate that this server made itself. Go on there. Settings, Encryption, tells how to end the warning."
    log "이 서버가 스스로 만든 인증서라서 브라우저가 처음에 경고합니다. 그대로 계속하면 되고, 경고를 없애는 방법은 관리/설정의 '접속 암호화'에 있습니다."
  elif [ -z "$TLS" ] && ! local_only && [ "${D_AQUILA_AUTH_MODE:-pam}" != "disabled" ] && [ "${D_AQUILA_COOKIE_SECURE:-false}" != "true" ]; then
    log "Passwords travel without encryption on this address. To encrypt them (HTTPS): sudo D_AQUILA_TLS=self bash scripts/install.sh"
    log "이 주소에서는 비밀번호가 암호화되지 않은 채 오갑니다. 암호화하려면(HTTPS): sudo D_AQUILA_TLS=self bash scripts/install.sh"
  fi
  if [ "${D_AQUILA_AUTH_MODE:-pam}" = "disabled" ]; then
    log "Nobody has to sign in. Everybody with an account on this server can open D-aquila, its logs included."
    log "로그인이 없습니다. 이 서버에 계정이 있는 사람은 누구나 D-aquila를 열어 로그까지 볼 수 있습니다."
  elif [ "$LOGIN" = "admins" ]; then
    for name in $(admin_groups); do
      who="$who, group $name" ko="$ko, $name 그룹"
    done
    for name in $(admin_users); do
      who="$who, $name" ko="$ko, $name"
    done
    log "Sign in as an administrator of this server: $who"
    log "이 서버의 관리자 계정으로 로그인하세요: $ko"
  fi
}

main() {
  need_root
  # Two at once would take the files from under each other.
  if command -v flock >/dev/null 2>&1 && exec 9> /run/d-aquila-install.lock; then
    flock -n 9 || die "This script is already running on this server. / 이 서버에서 이미 설치 프로그램이 실행 중입니다."
  fi
  case "${1:-}" in
    --restore) restore "${2:-}"; return ;;
    --back) go_back; return ;;
    --pack) pack "${2:-}"; return ;;
    --offline)
      [ -f "$REPO_ROOT/images.tar.gz" ] || die "There is no images.tar.gz here. Make it where there is internet: sudo bash scripts/install.sh --pack / 여기에 images.tar.gz가 없습니다. 인터넷이 되는 곳에서 이 명령으로 먼저 만드세요."
      docker info >/dev/null 2>&1 || die "Install and start Docker first, from the packages of your distribution. / 먼저 Docker를 설치하고 켜세요."
      OFFLINE="yes"
      shift
      ;;
    -*) die "Unknown: $1. There are --back, --restore FILE, --pack FILE and --offline." ;;
  esac
  # Everything is asked before anything is changed.
  check_settings
  choose_mode
  choose_access
  choose_encryption
  check_admin
  choose_collecting
  choose_exporter_mode "${1:-}"
  install_docker
  preflight
  keep_running
  load_images
  install_files
  keep_container_settings
  write_env
  [ "$COLLECT" != "true" ] || setup_exporters
  watch_own_disks
  start_app
  check_answers
  update_worked
  check_prometheus
  check_encryption
  check_user_permission
  open_firewall
  check_public_address
  rm -f "$INSTALL_DIR/generated/new-address"
  tell_notes
  log "Installation complete.$(version_in "$INSTALL_DIR" | sed 's/^/ D-aquila /')"
  say_how_to_open
  [ "$COLLECT" != "true" ] || log "Exporter report: $INSTALL_DIR/generated/exporters/install-report.txt"
}

main "$@"
