#!/usr/bin/env bash
# TickLock server installer. Safe to run any number of times (idempotent).
#
#   sudo bash infra/install.sh                # on the server (run by "1 · Set up server" via SSM)
#   sudo bash infra/install.sh --container-test  # CI: fresh Ubuntu 24.04 container, no systemd/AWS
#
# Installs Docker, a non-root service user, firewall, automatic security updates,
# AWS Time Sync (chrony), swap, secrets from AWS SSM Parameter Store, the Docker
# Compose stack with auto-restart, nightly encrypted backups and a health check.
set -Eeuo pipefail

CONTAINER_TEST=0
for arg in "$@"; do
  case "$arg" in
    --container-test) CONTAINER_TEST=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER=ticklock
ETC=/etc/ticklock
STATE=/var/lib/ticklock
BACKUPS=/var/backups/ticklock
LOG=/var/log/ticklock-install.log
REGION="${AWS_REGION:-}"

mkdir -p "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1
step() { printf '\n==> %s\n' "$*"; }
ok() { printf '    ok: %s\n' "$*"; }
have_systemd() { [ "$CONTAINER_TEST" = 0 ] && [ -d /run/systemd/system ]; }

[ "$(id -u)" = 0 ] || { echo "Run as root: sudo bash infra/install.sh"; exit 1; }
step "TickLock install started $(date -u +%FT%TZ) (repo: $REPO_DIR, container-test: $CONTAINER_TEST)"

# ------------------------------------------------------------------ packages
step "Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
PKGS=(ca-certificates curl git jq openssl chrony unattended-upgrades ufw cron gzip)
if [ "$CONTAINER_TEST" = 0 ]; then PKGS+=(docker.io docker-compose-v2); fi
apt-get install -y -qq --no-install-recommends "${PKGS[@]}" >/dev/null
ok "installed: ${PKGS[*]}"

if [ "$CONTAINER_TEST" = 0 ] && ! command -v aws >/dev/null 2>&1; then
  snap install aws-cli --classic >/dev/null
  ok "aws-cli installed (snap)"
fi

# ------------------------------------------------------------------ users and folders
step "Service user and folders"
if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /home/$APP_USER --shell /usr/sbin/nologin "$APP_USER"
  ok "created user $APP_USER"
else
  ok "user $APP_USER exists"
fi
if getent group docker >/dev/null; then usermod -aG docker "$APP_USER"; fi
install -d -m 0700 -o root -g root "$ETC"
install -d -m 0755 "$STATE"
install -d -m 0700 -o root -g root "$BACKUPS"
ok "folders ready"

# ------------------------------------------------------------------ time sync (clock drift must stay < 100 ms)
step "Time sync (AWS Time Sync via chrony)"
CHRONY_CONF=/etc/chrony/chrony.conf
if [ -f "$CHRONY_CONF" ] && ! grep -q "169.254.169.123" "$CHRONY_CONF"; then
  sed -i '1i server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4' "$CHRONY_CONF"
  ok "AWS Time Sync added"
else
  ok "chrony already configured"
fi
if have_systemd; then systemctl enable --now chrony >/dev/null 2>&1 && systemctl restart chrony; fi

# ------------------------------------------------------------------ automatic security updates
step "Automatic security updates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
cat > /etc/apt/apt.conf.d/52ticklock-upgrades <<'EOF'
// Security updates install automatically. No automatic reboots: a reboot would
// interrupt the Engine; "5 · Health check" reports when a reboot is pending.
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
EOF
ok "unattended-upgrades configured"

# ------------------------------------------------------------------ firewall (the AWS security group is the real gate)
step "Firewall"
if [ "$CONTAINER_TEST" = 0 ]; then
  ufw --force default deny incoming >/dev/null
  ufw --force default allow outgoing >/dev/null
  ufw allow 8080/tcp comment "TickLock API (CloudFront only, via security group)" >/dev/null
  ufw --force enable >/dev/null
  ok "ufw: deny incoming except 8080/tcp; no SSH"
else
  ok "skipped in container test"
fi

# ------------------------------------------------------------------ kernel / swap
step "Kernel settings and swap"
cat > /etc/sysctl.d/90-ticklock.conf <<'EOF'
vm.overcommit_memory = 1
vm.swappiness = 10
net.core.somaxconn = 1024
EOF
if [ "$CONTAINER_TEST" = 0 ]; then sysctl --system >/dev/null; fi
if [ "$CONTAINER_TEST" = 0 ] && ! swapon --show | grep -q /swapfile; then
  if [ ! -f /swapfile ]; then fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null; fi
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  ok "2 GB swap on"
else
  ok "swap unchanged"
fi

# ------------------------------------------------------------------ secrets (SSM Parameter Store → root-only env files)
step "Secrets"
bash "$REPO_DIR/infra/bin/render-env.sh" $([ "$CONTAINER_TEST" = 1 ] && echo "--test")
ok "wrote $ETC/app.env and $ETC/compose.env (mode 600)"

# ------------------------------------------------------------------ scripts, services and timers
step "Scripts, services and timers"
install -d -m 0755 /opt/ticklock/bin
for f in deploy.sh rollback.sh backup.sh healthcheck.sh render-env.sh; do
  install -m 0755 "$REPO_DIR/infra/bin/$f" "/opt/ticklock/bin/$f"
done
ln -sfn "$REPO_DIR" /opt/ticklock/current-src
cat > /etc/systemd/system/ticklock.service <<EOF
[Unit]
Description=TickLock stack (Docker Compose)
Requires=docker.service
After=docker.service network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$REPO_DIR/infra
ExecStart=/usr/bin/docker compose --env-file $ETC/compose.env -f $REPO_DIR/infra/docker-compose.yml up -d
ExecStop=/usr/bin/docker compose --env-file $ETC/compose.env -f $REPO_DIR/infra/docker-compose.yml stop
TimeoutStartSec=900

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/ticklock-backup.service <<'EOF'
[Unit]
Description=TickLock encrypted database backup
[Service]
Type=oneshot
ExecStart=/opt/ticklock/bin/backup.sh
EOF
cat > /etc/systemd/system/ticklock-backup.timer <<'EOF'
[Unit]
Description=Nightly TickLock backup (06:05 UTC)
[Timer]
OnCalendar=*-*-* 06:05:00 UTC
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/ticklock-health.service <<'EOF'
[Unit]
Description=TickLock health check
[Service]
Type=oneshot
ExecStart=/opt/ticklock/bin/healthcheck.sh --quiet
EOF
cat > /etc/systemd/system/ticklock-health.timer <<'EOF'
[Unit]
Description=TickLock health check every 5 minutes
[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF
ok "units written"

# ------------------------------------------------------------------ start
if have_systemd; then
  step "Starting Docker and the TickLock stack"
  systemctl enable --now docker >/dev/null
  systemctl daemon-reload
  systemctl enable ticklock.service ticklock-backup.timer ticklock-health.timer >/dev/null
  systemctl start ticklock-backup.timer ticklock-health.timer
  /opt/ticklock/bin/deploy.sh --local
else
  step "Container test: services not started (no systemd)"
fi

step "Install finished $(date -u +%FT%TZ)"
echo "TICKLOCK_INSTALL_OK"
