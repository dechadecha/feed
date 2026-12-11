#!/usr/bin/env bash
set -euo pipefail
: "${MAP_SEED_URL:?Укажи MAP_SEED_URL из GitHub Release}"
: "${MAP_SEED_SHA256:?Укажи MAP_SEED_SHA256 из Release}"
DATA_DIR="${MAP_DATA_DIR:-/opt/feed-platform/map/data}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl --fail --location "$MAP_SEED_URL" -o "$tmp/map-seed.tar.gz"
echo "$MAP_SEED_SHA256  $tmp/map-seed.tar.gz" | sha256sum --check -
tar -xzf "$tmp/map-seed.tar.gz" -C "$tmp"
install -d -m 750 "$DATA_DIR"
install -m 640 "$tmp/map-seed/map.db" "$DATA_DIR/map.db"
install -m 640 "$tmp/map-seed/domrf_russia.json" "$DATA_DIR/domrf_russia.json"
install -m 640 "$tmp/map-seed/market_domrf_audit.json" "$DATA_DIR/market_domrf_audit.json"
echo "Seed карты установлен в $DATA_DIR"
