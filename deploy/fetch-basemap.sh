#!/usr/bin/env bash
# Fetch a low-zoom world basemap (Protomaps, OpenStreetMap data) as a PMTiles extract into data/basemap/, where the
# web app serves it at /tiles/ under published maps.
#
#   deploy/fetch-basemap.sh [build]
#     build: a Protomaps daily build key such as 20261112.pmtiles (default: newest)
set -euo pipefail

PMTILES_VERSION=1.31.2
PMTILES_TAR="go-pmtiles_${PMTILES_VERSION}_Linux_x86_64.tar.gz"
PMTILES_SHA256=3ed7dbf4ec2e6dfe5e25b6f70d1ffc932729f93c86db353bf514dd71010a312f
WORLD_MAX_MB=1200
# the wording the archive carries in its own metadata
PROTOMAPS_ATTRIBUTION='<a href="https://www.openstreetmap.org/copyright" target="_blank">&copy; OpenStreetMap</a>'

root=$(cd "$(dirname "$0")/.." && pwd)
out="$root/data/basemap"
bin="$HOME/.local/bin"
mkdir -p "$out" "$bin"

if ! command -v pmtiles >/dev/null; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL -o "$tmp/$PMTILES_TAR" \
    "https://github.com/protomaps/go-pmtiles/releases/download/v${PMTILES_VERSION}/${PMTILES_TAR}"
  echo "$PMTILES_SHA256  $tmp/$PMTILES_TAR" | sha256sum --check --quiet
  tar -xzf "$tmp/$PMTILES_TAR" -C "$tmp" pmtiles
  install -m 755 "$tmp/pmtiles" "$bin/pmtiles"
  export PATH="$bin:$PATH"
fi

builds=$(curl -fsSL https://build-metadata.protomaps.dev/builds.json)
build=${1:-$(python3 -c 'import json, sys; print(max(b["key"] for b in json.load(sys.stdin)))' <<<"$builds")}
b3sum=$(python3 -c 'import json, sys; print(next(b["b3sum"] for b in json.load(sys.stdin) if b["key"] == sys.argv[1]))' \
  "$build" <<<"$builds")

# The size a dry run reports, in megabytes: dry_mb <source> <maxzoom>
dry_mb() {
  pmtiles extract "$1" /dev/null --maxzoom="$2" "${@:3}" --dry-run 2>&1 |
    python3 -c '
import re, sys
text = sys.stdin.read()
sizes = re.findall(r"([\d.]+)\s*([KMG]i?B)", text)
if not sizes:
    sys.exit("the dry run reported no size:\n" + text)
n, unit = sizes[-1]
print(round(float(n) * {"K": 1 / 1024, "M": 1, "G": 1024}[unit[0]]))'
}

protomaps="https://build.protomaps.com/$build"

# The whole world, from zoom 7 stepping down to 6 and then 5 while the extract is over the cap.
world_zoom=7
mb=$(dry_mb "$protomaps" "$world_zoom")
while ((mb > WORLD_MAX_MB && world_zoom > 5)); do
  world_zoom=$((world_zoom - 1))
  mb=$(dry_mb "$protomaps" "$world_zoom")
done
echo "world: build $build, maxzoom $world_zoom, about $mb MB"
pmtiles extract "$protomaps" "$out/world.pmtiles" --maxzoom="$world_zoom"
cat >"$out/SOURCE.txt" <<EOF
Protomaps build: $build
b3sum: $b3sum
World maxzoom: $world_zoom
Fetched: $(date -u +%Y-%m-%d)

$PROTOMAPS_ATTRIBUTION
EOF
ls -l "$out"
