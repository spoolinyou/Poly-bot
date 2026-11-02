#!/usr/bin/env bash
# Export non-secret deploy settings (config/deploy.env, overridden by GitHub variables) to $GITHUB_ENV.
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
while IFS='=' read -r k v; do
  [[ -z "$k" || "$k" =~ ^# ]] && continue
  override="VAR_$k"
  val="${!override:-$v}"
  echo "$k=$val" >> "${GITHUB_ENV:-/dev/stdout}"
done < "$root/config/deploy.env"
