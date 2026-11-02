#!/usr/bin/env bash
# Encrypted database backup (AES-256, key in SSM /ticklock/generated/BACKUP_KEY).
# High-volume raw market tables are covered by the daily encrypted EBS snapshots instead.
set -Eeuo pipefail
ETC=/etc/ticklock
OUT=/var/backups/ticklock
SRC="$(readlink -f /opt/ticklock/current-src)"
COMPOSE=(docker compose --env-file "$ETC/compose.env" -f "$SRC/infra/docker-compose.yml")
mkdir -p "$OUT"; chmod 700 "$OUT"
f="$OUT/ticklock-$(date -u +%Y%m%dT%H%MZ).dump.enc"
"${COMPOSE[@]}" exec -T db pg_dump -U ticklock -d ticklock -Fc \
  --exclude-table-data='book_snapshots' --exclude-table-data='spot_ticks' --exclude-table-data='feed_health' \
  --exclude-table-data='_timescaledb_internal.*' \
  | openssl enc -aes-256-cbc -pbkdf2 -salt -pass "file:$ETC/backup.key" > "$f"
size=$(stat -c %s "$f")
[ "$size" -gt 1000 ] || { echo "BACKUP_FAILED: file too small ($size bytes)"; rm -f "$f"; exit 1; }
ls -1t "$OUT"/ticklock-*.dump.enc | tail -n +15 | xargs -r rm -f
echo "BACKUP_OK $f ($size bytes); kept $(ls -1 "$OUT"/ticklock-*.dump.enc | wc -l) backups"
