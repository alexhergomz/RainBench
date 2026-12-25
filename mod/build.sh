#!/usr/bin/env bash
# Build the mod and copy it into game/, never into the Steam install.
# Runs with a memory cap and low priority.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export DOTNET_ROOT="${DOTNET_ROOT:-$ROOT/.toolchain/dotnet}" DOTNET_CLI_HOME="$ROOT/.toolchain/home" \
       NUGET_PACKAGES="$ROOT/.toolchain/nuget" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
RW="${RAINWORLD_DIR:-$HOME/.steam/steam/steamapps/common/Rain World}"
nice -n 10 systemd-run --user --scope --quiet -p MemoryMax=2G -p MemorySwapMax=0 \
    "$DOTNET_ROOT/dotnet" build "$ROOT/mod/Core/Core.csproj" -c Release -m:1 -v quiet -nodeReuse:false \
    -p:UseSharedCompilation=false -p:RainWorldDir="$RW"
G="$ROOT/game/rw"
[ -d "$G/BepInEx" ] || { echo "built; no game folder yet (python -m rainbench.game setup)"; exit 0; }
mkdir -p "$G/BepInEx/rainbench"
install -m 644 "$ROOT/mod/Loader/bin/Release/RainBench.dll" "$G/BepInEx/plugins/RainBench.dll"
install -m 644 "$ROOT/mod/Core/bin/Release/RainBenchCore.dll" "$G/BepInEx/rainbench/.new"
mv -f "$G/BepInEx/rainbench/.new" "$G/BepInEx/rainbench/RainBenchCore.dll"
echo "installed into $G"
