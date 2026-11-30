#!/usr/bin/env bash
# Prepares Ubuntu 24.04 (on Windows: inside WSL 2) to run this repository's GitHub Actions jobs on
# the owner's own PC — self-hosted runners don't use the account's Actions minutes (D60).
# Installs what GitHub's ubuntu-24.04 machines have and the jobs use: git, jq, Python 3.12 + venv,
# Docker Engine + Compose (service containers, the compose smoke test), Node 22, Go (gitleaks and
# actionlint are built from source), the AWS CLI v2 and the GitHub CLI. Safe to run again.
# Run as your normal user:  bash setup-wsl-runner.sh
set -euo pipefail
[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user (it uses sudo where needed)."; exit 1; }
. /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || echo "Note: made for Ubuntu 24.04; this is ${PRETTY_NAME:-unknown}."
ARCH=$(dpkg --print-architecture)       # amd64 (most PCs) or arm64
NODE_VERSION=22.12.0
GO_VERSION=1.23.4

echo "== apt packages (Ubuntu archive)"
sudo apt-get update -qq
sudo apt-get install -y -qq git jq curl unzip zip ca-certificates gnupg build-essential \
  python3 python3-venv python3-pip docker.io docker-compose-v2 docker-buildx

echo "== Docker for this user (jobs start containers)"
sudo systemctl enable --now docker 2>/dev/null || sudo service docker start
sudo usermod -aG docker "$USER"

echo "== passwordless sudo for apt (the browser tests install Chromium's libraries)"
echo "$USER ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/bin/apt, /usr/bin/dpkg" | sudo tee /etc/sudoers.d/gh-runner-apt >/dev/null
sudo chmod 440 /etc/sudoers.d/gh-runner-apt

echo "== keep jobs away from your Windows files (this Ubuntu is only for the runner)"
if grep -qi microsoft /proc/version; then
  sudo tee /etc/wsl.conf >/dev/null <<'CONF'
[boot]
systemd=true
[automount]
enabled=false
[interop]
enabled=false
appendWindowsPath=false
CONF
  echo "  wrote /etc/wsl.conf: systemd on; Windows drives and programs not reachable from here"
fi

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

echo "== Node $NODE_VERSION (nodejs.org, checksum verified)"
if ! node --version 2>/dev/null | grep -q "^v${NODE_VERSION%%.*}\."; then
  na=$([ "$ARCH" = arm64 ] && echo arm64 || echo x64)
  f="node-v$NODE_VERSION-linux-$na.tar.xz"
  curl -fsSLo "$tmp/$f" "https://nodejs.org/dist/v$NODE_VERSION/$f"
  curl -fsSLo "$tmp/SHASUMS256.txt" "https://nodejs.org/dist/v$NODE_VERSION/SHASUMS256.txt"
  (cd "$tmp" && grep " $f\$" SHASUMS256.txt | sha256sum -c -)
  sudo tar -xJf "$tmp/$f" -C /usr/local --strip-components=1
fi

echo "== Go $GO_VERSION (go.dev, checksum verified)"
if ! /usr/local/go/bin/go version 2>/dev/null | grep -q "go$GO_VERSION "; then
  f="go$GO_VERSION.linux-$ARCH.tar.gz"
  curl -fsSLo "$tmp/$f" "https://go.dev/dl/$f"
  want=$(curl -fsSL "https://go.dev/dl/?mode=json&include=all" | jq -r --arg f "$f" '.[].files[] | select(.filename==$f) | .sha256')
  echo "$want  $tmp/$f" | sha256sum -c -
  sudo rm -rf /usr/local/go && sudo tar -xzf "$tmp/$f" -C /usr/local
fi
sudo ln -sf /usr/local/go/bin/go /usr/local/bin/go

echo "== AWS CLI v2 (awscli.amazonaws.com)"
if ! aws --version 2>/dev/null | grep -q "aws-cli/2"; then
  aa=$([ "$ARCH" = arm64 ] && echo aarch64 || echo x86_64)
  curl -fsSLo "$tmp/awscli.zip" "https://awscli.amazonaws.com/awscli-exe-linux-$aa.zip"
  unzip -q "$tmp/awscli.zip" -d "$tmp" && sudo "$tmp/aws/install" --update
fi

echo "== GitHub CLI (GitHub's apt repository)"
if ! command -v gh >/dev/null; then
  sudo mkdir -p -m 755 /etc/apt/keyrings
  curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg >/dev/null
  sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
  echo "deb [arch=$ARCH signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
    | sudo tee /etc/apt/sources.list.d/github-cli.list >/dev/null
  sudo apt-get update -qq && sudo apt-get install -y -qq gh
fi

echo
echo "Installed:"
for c in git jq python3 docker node npm go aws gh; do printf '  %-8s %s\n' "$c" "$($c --version 2>&1 | head -1)"; done
docker compose version | sed 's/^/  /'
echo
echo "Done. Close this window and open Ubuntu again (so Docker works without sudo), then follow"
echo "step 4 of docs/self-hosted-runner.md to connect the runner to GitHub."
