#!/bin/sh
# Make the live page reachable from the internet and print its link.
#
#   sh live/tunnel.sh         start it, or show the link if it is already running
#   sh live/tunnel.sh stop    take it offline. The next start gets a new address
cd "$(dirname "$0")/.." || exit 1
if [ "$1" = stop ]; then systemctl --user stop rainbench-tunnel rainbench-live rainbench-story rainbench-answers; echo "stopped"; exit; fi
on() { systemctl --user is-active -q "$1"; }
on rainbench-live || systemd-run --user -q --unit=rainbench-live --nice=10 -p MemoryMax=400M -p CPUQuota=100% -p NoNewPrivileges=yes -p Restart=on-failure -p RestartSec=20 --working-directory="$PWD" "$(command -v python3)" -u live/server.py
on rainbench-story || systemd-run --user -q --unit=rainbench-story --nice=15 -p MemoryMax=900M -p CPUQuota=50% -p NoNewPrivileges=yes -p Restart=on-failure -p RestartSec=60 --working-directory="$PWD" "$(command -v python3)" -u live/story.py
# The tunnel runs in a container that contains nothing but its own program
on rainbench-tunnel || systemd-run --user -q --unit=rainbench-tunnel --nice=10 -p ExecStop="$(command -v docker) stop -t 3 rainbench-tunnel" \
    "$(command -v docker)" run --rm --init --name rainbench-tunnel --network host --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 300m --cpus 0.5 \
    --user 65534:65534 -v "$PWD/.toolchain/cloudflared/cloudflared:/cloudflared:ro" rainbench-box /cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8377
id=$(systemctl --user show -P InvocationID rainbench-tunnel)
for _ in $(seq 30); do
    url=$(journalctl --user _SYSTEMD_INVOCATION_ID="$id" -o cat 2>/dev/null | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1)
    [ -n "$url" ] && break; sleep 1
done
[ -n "$url" ] || { echo "no address yet; see: journalctl --user -u rainbench-tunnel"; exit 1; }
echo "$url/$(python3 -c 'import json; print(json.load(open("live/secret.json"))["path"])')/"
