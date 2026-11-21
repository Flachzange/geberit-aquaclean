#!/usr/bin/env bash
# Run the isolated probe with the existing image/config; restart the bridge on exit.
set -euo pipefail

action="${1:-inspect}"
case "$action" in
  inspect) probe_args=() ;;
  try) probe_args=(--experimental-mera-command19) ;;
  stop) probe_args=(--stop) ;;
  *) echo "Usage: $0 [inspect|try|stop] [container]" >&2; exit 2 ;;
esac
container="${2:-}"
if [[ -z "$container" ]]; then
  candidates=()
  while IFS= read -r name; do
    if [[ "${name,,}" == *geberit*aquaclean* ]]; then
      candidates+=("$name")
    fi
  done < <(docker ps --format '{{.Names}}')
  if [[ "${#candidates[@]}" != 1 ]]; then
    echo "Specify one running bridge container as the second argument. Candidates:" >&2
    printf '%s\n' "${candidates[@]}" >&2
    exit 2
  fi
  container="${candidates[0]}"
fi
if [[ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]]; then
  echo "The selected bridge container must be running." >&2
  exit 2
fi
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ ! -f "$script_dir/seat-heating-probe.py" ]]; then
  echo "Place seat-heating-probe.py beside this runner." >&2
  exit 2
fi

umask 077
temp_dir="$(mktemp -d)"
probe_container="aquaclean-seat-probe-$(basename "$temp_dir" | tr '[:upper:]' '[:lower:]')"
bridge_stopped=0
cleanup() {
  local result=$?
  trap - EXIT
  if docker inspect "$probe_container" >/dev/null 2>&1; then
    docker stop --time 30 "$probe_container" >/dev/null || result=1
  fi
  if [[ "$bridge_stopped" == 1 ]]; then
    docker start "$container" >/dev/null || result=1
  fi
  rm -rf -- "$temp_dir"
  exit "$result"
}
trap cleanup EXIT

# Use the exact image already running, without rebuilding or installing a branch.
image_id="$(docker inspect --format '{{.Image}}' "$container")"
config_path="$(docker exec "$container" python -c 'from pathlib import Path; import aquaclean_console_app; print(Path(aquaclean_console_app.__file__).parent / "config.ini")')"
docker cp -L "$container:$config_path" "$temp_dir/config.ini" >/dev/null
cp -- "$script_dir/seat-heating-probe.py" "$temp_dir/seat-heating-probe.py"
chmod 600 "$temp_dir/config.ini"

log_path="${PWD}/aquaclean-seat-heating-$(date -u +%Y%m%dT%H%M%SZ).jsonl"
echo "Pausing bridge by stopping $container; it will be restarted when the probe exits." >&2
bridge_stopped=1
docker stop --time 30 "$container" >/dev/null
docker run --rm --name "$probe_container" --network host --user 0:0 \
  --mount "type=bind,source=$temp_dir,target=/probe,readonly" \
  --entrypoint python "$image_id" \
  /probe/seat-heating-probe.py --config /probe/config.ini "${probe_args[@]}" \
  | tee "$log_path"
echo "Probe output: $log_path" >&2
