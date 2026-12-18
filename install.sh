#!/usr/bin/env bash
# Install or update ValidatorWatch. Safe to run again.
#
#   ~/validatorwatch/install.sh
#
# Run from a checkout, it updates that checkout. Otherwise it clones into
# ~/validatorwatch. It writes .env if you do not already have one, then
# starts the dashboard. Later runs pull and rebuild. An existing .env is
# left alone.
#
# The clone URL defaults to GitHub. Set VALIDATORWATCH_REPO to use a
# different URL.
#
#   VALIDATORWATCH_DIR=/opt/validatorwatch ./install.sh
#   VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
#
# This does not start the No-IP updater.

set -euo pipefail

# GitHub unless VALIDATORWATCH_REPO is set.
REPO_URL="${VALIDATORWATCH_REPO:-https://github.com/DavidFeder/validatorwatch}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${VALIDATORWATCH_DIR:-}" ]]; then
  TARGET="${VALIDATORWATCH_DIR}"
elif [[ -d "${SCRIPT_DIR}/.git" && -f "${SCRIPT_DIR}/docker-compose.yml" ]]; then
  TARGET="${SCRIPT_DIR}"
else
  TARGET="${HOME}/validatorwatch"
fi

die() {
  echo "error: $*" >&2
  exit 1
}

if ! command -v docker >/dev/null 2>&1; then
  die "Docker is not installed. Install Docker Engine, then run this again."
fi

if ! docker compose version >/dev/null 2>&1; then
  die "Docker Compose is not available. Install the Docker Compose plugin (the 'docker compose' command), then run this again."
fi

if ! command -v git >/dev/null 2>&1; then
  die "git is not installed. Install git, then run this again."
fi

if ! docker info >/dev/null 2>&1; then
  die "Docker is installed, but this user cannot talk to the Docker daemon. Start Docker, or add this user to the docker group, then run this again."
fi

if [[ -d "${TARGET}/.git" ]]; then
  echo "Updating ${TARGET}"
  git -C "${TARGET}" pull --ff-only
elif [[ -e "${TARGET}" ]]; then
  die "${TARGET} already exists and is not a ValidatorWatch git checkout. Set VALIDATORWATCH_DIR, or move that directory aside."
else
  echo "Cloning ${REPO_URL} into ${TARGET}"
  git clone "${REPO_URL}" "${TARGET}"
fi

env_file="${TARGET}/.env"
if [[ -f "${env_file}" ]]; then
  echo "Keeping existing ${env_file}"
else
  cat > "${env_file}" << 'EOF'
CONTAINER_GETH=geth
CONTAINER_BEACON=beacon
CONTAINER_VALIDATOR=validator
CONTAINER_MEVBOOST=mev-boost
BIND_ADDRESS=0.0.0.0
PORT=8080
GETH_P2P_PORT=30303
BEACON_P2P_PORT=12000,13000
EOF
  chmod 600 "${env_file}"
  echo "Wrote ${env_file}"
fi

cd "${TARGET}"
docker compose up -d --build

port="8080"
bind="0.0.0.0"
while IFS= read -r line || [[ -n "${line}" ]]; do
  case "${line}" in
    ''|\#*) continue ;;
  esac
  key="${line%%=*}"
  value="${line#*=}"
  value="${value%"${value##*[![:space:]]}"}"
  value="${value#"${value%%[![:space:]]*}"}"
  case "${key}" in
    PORT) port="${value}" ;;
    BIND_ADDRESS) bind="${value}" ;;
  esac
done < "${env_file}"

lan_ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"

echo
echo "ValidatorWatch is running."
if [[ "${bind}" == "0.0.0.0" || "${bind}" == "::" ]]; then
  echo "On this machine:  http://127.0.0.1:${port}"
  if [[ -n "${lan_ip}" ]]; then
    echo "From your LAN:    http://${lan_ip}:${port}"
  fi
else
  echo "Open: http://${bind}:${port}"
fi
echo
echo "Logs:   cd ${TARGET} && docker compose logs -f validatorwatch"
echo "Stop:   cd ${TARGET} && docker compose stop"
echo "Update: ${TARGET}/install.sh"
echo
echo "Container names and ports are in ${env_file}."
echo "Edit that file, then run the update command above."
echo "The No-IP updater was not started."
