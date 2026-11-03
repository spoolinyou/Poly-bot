#!/usr/bin/env bash
# Copy secrets from GitHub (environment variables in this job) to AWS SSM Parameter Store,
# and create the generated ones once. Never prints a value.
set -Eeuo pipefail
put() { aws ssm put-parameter --name "$1" --type SecureString --value "$2" --overwrite >/dev/null; }
# Synced from GitHub secrets: present → stored, absent → removed from the server
for name in POLYMARKET_KEY_ID POLYMARKET_SECRET_KEY ANTHROPIC_API_KEY SMTP_HOST SMTP_PORT SMTP_USERNAME \
            SMTP_PASSWORD SMTP_FROM STRIPE_SECRET_KEY STRIPE_PUBLISHABLE_KEY STRIPE_WEBHOOK_SECRET TICKLOCK_GH_TOKEN; do
  value="${!name:-}"
  if [ -n "$value" ]; then
    put "/ticklock/app/$name" "$value"; echo "synced $name"
  elif aws ssm get-parameter --name "/ticklock/app/$name" >/dev/null 2>&1; then
    aws ssm delete-parameter --name "/ticklock/app/$name" >/dev/null; echo "removed $name (no longer in GitHub)"
  fi
done
# Generated once, kept forever (rotating them would sign everyone out / break backups)
for name in POSTGRES_PASSWORD SESSION_SECRET ORIGIN_SECRET_CLOUDFRONT ORIGIN_SECRET_WORKER BACKUP_KEY; do
  if ! aws ssm get-parameter --name "/ticklock/generated/$name" >/dev/null 2>&1; then
    put "/ticklock/generated/$name" "$(openssl rand -hex 32)"; echo "generated $name"
  else
    echo "kept $name"
  fi
done
