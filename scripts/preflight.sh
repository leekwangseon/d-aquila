#!/usr/bin/env bash
set -euo pipefail

# sudo looks in fewer places. Slurm built from source is usually in one of these.
export PATH="$PATH:/usr/local/bin:/opt/slurm/bin"

echo "== d-aquila preflight =="

if command -v squeue >/dev/null 2>&1; then
  echo "Slurm client: OK ($(command -v squeue))"
else
  echo "Slurm client: missing"
fi

if [ -d /etc/slurm ] || [ -d /etc/slurm-llnl ]; then
  echo "Slurm config: OK"
else
  echo "Slurm config: missing"
fi

if [ -S /run/munge/munge.socket.2 ] || [ -S /var/run/munge/munge.socket.2 ]; then
  echo "Munge socket: OK"
else
  echo "Munge socket: missing"
fi

for url in "${D_AQUILA_PROMETHEUS_URL:-http://localhost:9090}" http://localhost:9090 http://127.0.0.1:9090; do
  # Cockpit, which Rocky Linux offers on port 9090, says 200 to every address. So ask what D-aquila will ask.
  answer="$(curl -fsS --noproxy '*' -m 10 "$url/api/v1/query?query=1" 2>/dev/null || true)"
  if [[ "$answer" == *'"status":"success"'* ]]; then
    echo "Prometheus: OK ($url)"
    exit 0
  fi
done

echo "Prometheus: not running yet (bundled Prometheus will be started by install.sh)"
