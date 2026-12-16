#!/usr/bin/env bash
# setup-docker-in-wsl.sh - install Docker Engine + Compose inside WSL Ubuntu.
#
# WSL-side half of scripts/dev/recreate-wsl-docker.ps1 (see docker/README.md).
# Restores the setup that previously ran in the deleted Ubuntu-24.04 distro:
# Ubuntu's docker.io package + docker-compose-v2, docker service enabled under
# systemd, current user added to the docker group, hello-world verified.
#
# Idempotent: safe to re-run. apt is only invoked when docker/compose are
# missing, `systemctl enable` and `usermod -aG` are no-ops when already set,
# and an already-correct /etc/wsl.conf is left untouched.
#
# Exit codes:
#   0  Docker Engine + Compose installed/verified, hello-world passed
#   1  error (apt, service start, or hello-world failed)
#   3  /etc/wsl.conf needed systemd=true (or systemd is not PID 1 yet):
#      the caller must run `wsl --shutdown` from PowerShell, then re-run.
#      recreate-wsl-docker.ps1 handles this automatically.
#
# Run from PowerShell (normal path):
#   wsl -d Ubuntu-24.04 -- bash /mnt/d/code/Side_projects/ai/scripts/dev/setup-docker-in-wsl.sh
# Or from inside the distro:
#   ~/ai/scripts/dev/setup-docker-in-wsl.sh   (path depends on where the repo is)

set -euo pipefail

say()  { printf '[setup-docker] %s\n' "$*"; }
warn() { printf '[setup-docker] WARN: %s\n' "$*" >&2; }
die()  { printf '[setup-docker] ERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Preconditions
# ---------------------------------------------------------------------------
[ "$(uname -s)" = "Linux" ] || die "this script must run inside WSL/Linux, not on Windows."
command -v apt-get >/dev/null 2>&1 || die "apt-get not found - expected an Ubuntu (apt-based) distro."

if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    if [ "${ID:-}" != "ubuntu" ]; then
        warn "distro ID is '${ID:-unknown}', expected 'ubuntu'; continuing anyway (apt-based)."
    fi
fi

# sudo: passwordless if available (previous distro was set up that way),
# otherwise plain sudo (may prompt once, interactively).
if [ "$(id -u)" -eq 0 ]; then
    SUDO=()
    say "running as root; sudo not needed."
elif sudo -n true 2>/dev/null; then
    SUDO=(sudo -n)
    say "passwordless sudo detected."
else
    SUDO=(sudo)
    say "sudo may prompt for your password."
fi

# User who should join the docker group: the caller, or $SUDO_USER under sudo.
TARGET_USER="$(id -un)"
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
    TARGET_USER="$SUDO_USER"
fi

# Repo root (this file lives in scripts/dev/) - used only for the final hints.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$(dirname "$SCRIPT_DIR")")"

# Soft disk warning inside the distro (the hard preflight is on the Windows
# side in recreate-wsl-docker.ps1, where the VHDX actually lives).
avail_kb="$(df --output=avail -k / 2>/dev/null | tail -n 1 | tr -d ' ' || true)"
if [ -n "${avail_kb:-}" ] && [ "$avail_kb" -lt 10485760 ] 2>/dev/null; then
    warn "less than 10 GB free inside the distro filesystem; Docker images will need more."
fi

# ---------------------------------------------------------------------------
# systemd in /etc/wsl.conf (must be PID 1 or `systemctl` cannot run services)
# ---------------------------------------------------------------------------
ensure_systemd_conf() {
    local conf=/etc/wsl.conf changed=0
    if [ ! -f "$conf" ]; then
        say "no /etc/wsl.conf found; creating it with systemd enabled."
        printf '[boot]\nsystemd=true\n' | "${SUDO[@]}" tee "$conf" >/dev/null
        changed=1
    elif grep -qE '^[[:space:]]*systemd[[:space:]]*=' "$conf"; then
        if grep -qE '^[[:space:]]*systemd[[:space:]]*=[[:space:]]*true' "$conf"; then
            say "/etc/wsl.conf already enables systemd."
        else
            say "setting systemd=true in /etc/wsl.conf."
            "${SUDO[@]}" sed -i -E 's/^[[:space:]]*systemd[[:space:]]*=.*/systemd=true/' "$conf"
            changed=1
        fi
    elif grep -qE '^[[:space:]]*\[boot\]' "$conf"; then
        say "adding systemd=true under [boot] in /etc/wsl.conf."
        "${SUDO[@]}" sed -i '/^[[:space:]]*\[boot\]/a systemd=true' "$conf"
        changed=1
    else
        say "appending [boot] systemd=true to /etc/wsl.conf."
        printf '\n[boot]\nsystemd=true\n' | "${SUDO[@]}" tee -a "$conf" >/dev/null
        changed=1
    fi
    return "$changed"
}

pid1_is_systemd() {
    local comm
    comm="$(ps -p 1 -o comm= 2>/dev/null | tr -d '[:space:]')"
    [ "$comm" = "systemd" ]
}

ensure_systemd_conf || CONF_CHANGED=1
if ! pid1_is_systemd; then
    if [ "${CONF_CHANGED:-0}" = "1" ]; then
        say "/etc/wsl.conf now enables systemd, but this boot is not running it yet."
    else
        say "systemd is configured but is not PID 1 in this boot (stale boot?)."
    fi
    say "From PowerShell run:  wsl --shutdown"
    say "Then re-run the setup (recreate-wsl-docker.ps1 does this for you)."
    exit 3
fi
say "systemd is PID 1."

# ---------------------------------------------------------------------------
# Install docker.io + docker-compose-v2 (Ubuntu packages, as before)
# ---------------------------------------------------------------------------
have_docker()  { command -v docker >/dev/null 2>&1; }
have_compose() { docker compose version >/dev/null 2>&1; }

if have_docker && have_compose; then
    say "docker + compose already present; skipping apt install."
elif have_docker; then
    say "docker present but compose plugin missing; installing docker-compose-v2 only."
    "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get update
    "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive \
        apt-get install -y --no-install-recommends docker-compose-v2
else
    say "installing docker.io + docker-compose-v2 (this can take a few minutes)..."
    "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get update
    "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive \
        apt-get install -y --no-install-recommends docker.io docker-compose-v2
fi

have_docker || die "docker CLI still not found after install."
have_compose || die "docker compose plugin still not found after install."

# ---------------------------------------------------------------------------
# Enable + start the docker service
# ---------------------------------------------------------------------------
"${SUDO[@]}" systemctl enable docker >/dev/null 2>&1 \
    || warn "systemctl enable docker failed (continuing; checking service state next)."

if ! systemctl is-active --quiet docker; then
    "${SUDO[@]}" systemctl start docker \
        || "${SUDO[@]}" service docker start \
        || die "could not start the docker service. Recent journal: journalctl -u docker -n 50 --no-pager"
fi

say "waiting for the docker daemon..."
for _ in $(seq 1 15); do
    if systemctl is-active --quiet docker && "${SUDO[@]}" docker info >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
systemctl is-active --quiet docker \
    || die "docker service is not active. Check: journalctl -u docker -n 50 --no-pager"
"${SUDO[@]}" docker info >/dev/null 2>&1 \
    || die "docker daemon did not answer 'docker info'. Check: journalctl -u docker -n 50 --no-pager"
say "docker daemon is up."

# ---------------------------------------------------------------------------
# Add the user to the docker group (effective in new shells)
# ---------------------------------------------------------------------------
if [ "$TARGET_USER" != "root" ] && getent group docker >/dev/null 2>&1; then
    "${SUDO[@]}" usermod -aG docker "$TARGET_USER"
    if id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx docker; then
        say "user '$TARGET_USER' is in the docker group (applies to new shells)."
    else
        warn "user '$TARGET_USER' does not appear in the docker group yet; check 'id -nG $TARGET_USER'."
    fi
elif [ "$TARGET_USER" = "root" ]; then
    say "running as root; docker group membership not applicable."
fi

# ---------------------------------------------------------------------------
# Verify: versions + hello-world
# ---------------------------------------------------------------------------
# Prefer plain `docker` (works once group membership is active in this
# session); fall back to sudo so verification works in the very shell that
# just added the group.
if docker info >/dev/null 2>&1; then
    DOCKER=(docker)
else
    DOCKER=("${SUDO[@]}" docker)
fi

say "docker version:"
"${DOCKER[@]}" version
say "docker compose version:"
"${DOCKER[@]}" compose version

say "running hello-world (pulls a tiny test image)..."
if hello_out="$("${DOCKER[@]}" run --rm hello-world 2>&1)" && printf '%s' "$hello_out" | grep -q "Hello from Docker!"; then
    say "hello-world OK."
else
    printf '%s\n' "$hello_out" >&2
    die "hello-world failed (daemon is up; this usually means no network access to Docker Hub - check connectivity and re-run)."
fi

# ---------------------------------------------------------------------------
# Next steps
# ---------------------------------------------------------------------------
cat <<EOF

[setup-docker] DONE. Docker Engine + Compose are installed and verified.

Next steps:
  1. Make the docker group take effect in this shell (or just open a new one):
       newgrp docker
  2. Go to the repo and generate a gateway token (required before 'up'):
       cd $REPO_ROOT
       export JARVIS_GATEWAY_TOKEN="\$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  3. Build + start a profile (first build repopulates the image cache and
     downloads the CPU torch stack - expect several GB inside the VHDX):
       docker compose --profile core up --build
     Other profiles: voice (8001), vision (8002), research (8003), security (8004).

From Windows PowerShell you can also drive the distro directly, e.g.:
  wsl -d Ubuntu-24.04 -- docker compose --profile core up --build
(The docker CLI is deliberately not installed on Windows; see docker/README.md.)

To reclaim the disk space again when you no longer need Docker:
  wsl --unregister Ubuntu-24.04     (run in PowerShell; deletes the distro)
EOF
