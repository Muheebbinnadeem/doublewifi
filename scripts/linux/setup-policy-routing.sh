#!/usr/bin/env bash
# Configure or restore Linux source-based policy routing (and optional ECMP multipath) for DoubleWiFi.
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root (e.g., sudo $0 ${*:-apply})" >&2
  exit 1
fi

ACTION="${1:-apply}"
ECMP=0
if [[ "${2:-}" == "--ecmp" ]] || [[ "${1:-}" == "--ecmp" ]]; then
  ECMP=1
  [[ "$ACTION" == "--ecmp" ]] && ACTION="apply"
fi

restore_routes() {
  for p in $(ip rule show | awk -F: '/^101[0-9]{2}:/ {print $1}'); do
    ip rule del pref "$p" 2>/dev/null || true
  done
  for t in $(seq 101 130); do
    ip route flush table "$t" 2>/dev/null || true
  done
  if [[ -f /tmp/doublewifi-default-route.bak ]]; then
    ip route del default 2>/dev/null || true
    while IFS= read -r line; do
      [[ -n "$line" ]] && ip route replace $line || true
    done < /tmp/doublewifi-default-route.bak
    rm -f /tmp/doublewifi-default-route.bak
  fi
  echo "[DoubleWiFi] Restored default Linux routing."
}

apply_routes() {
  for p in $(ip rule show | awk -F: '/^101[0-9]{2}:/ {print $1}'); do
    ip rule del pref "$p" 2>/dev/null || true
  done
  for t in $(seq 101 130); do
    ip route flush table "$t" 2>/dev/null || true
  done

  sysctl -q -w net.ipv4.conf.all.rp_filter=2 || true

  local idx=1
  local nexthops=""
  local count=0

  while read -r dev gw; do
    [[ -z "$dev" || -z "$gw" ]] && continue
    [[ "$dev" =~ ^(lo|docker|veth|br-|virbr) ]] && continue

    local cidr
    cidr="$(ip -4 -o addr show dev "$dev" scope global | awk '{print $4; exit}')"
    [[ -z "$cidr" ]] && continue

    local ip_only="${cidr%%/*}"
    local net_cidr
    net_cidr="$(python3 -c "import ipaddress,sys; print(ipaddress.IPv4Network(sys.argv[1], strict=False))" "$cidr")"

    local table_id=$((100 + idx))
    local prio=$((10100 + idx))

    sysctl -q -w "net.ipv4.conf.${dev}.rp_filter=2" || true
    ip route replace "$net_cidr" dev "$dev" src "$ip_only" table "$table_id"
    ip route replace default via "$gw" dev "$dev" src "$ip_only" table "$table_id"
    ip rule add from "${ip_only}/32" table "$table_id" priority "$prio"

    echo "[DoubleWiFi] Policy rule: ${dev} (${ip_only}) -> gw ${gw} (table ${table_id})"
    nexthops="${nexthops} nexthop via ${gw} dev ${dev} weight 1"
    idx=$((idx + 1))
    count=$((count + 1))
  done < <(ip -4 route show default | awk '{
    dev=""; gw="";
    for(i=1;i<=NF;i++){
      if($i=="via") gw=$(i+1);
      if($i=="dev") dev=$(i+1);
    }
    if(dev!="" && gw!="") print dev, gw;
  }')

  if [[ "$count" -eq 0 ]]; then
    echo "[DoubleWiFi] No active IPv4 default gateways found." >&2
    exit 1
  fi

  if [[ "$ECMP" -eq 1 && "$count" -ge 2 ]]; then
    if [[ ! -f /tmp/doublewifi-default-route.bak ]]; then
      ip route show default > /tmp/doublewifi-default-route.bak
    fi
    sysctl -q -w net.ipv4.fib_multipath_hash_policy=1 || true
    # shellcheck disable=SC2086
    ip route replace default $nexthops
    echo "[DoubleWiFi] Enabled kernel ECMP multipath across ${count} interfaces."
  fi
}

case "$ACTION" in
  apply)
    apply_routes
    ;;
  restore)
    restore_routes
    ;;
  *)
    echo "Usage: sudo $0 [apply [--ecmp] | restore]" >&2
    exit 1
    ;;
esac
