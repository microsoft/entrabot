#!/bin/bash
# Throwaway Macs for testing the macOS sandbox: Tart virtual machines on an Apple silicon Mac.
#
#   scripts/macvm.sh up [NAME]             create and start a Mac, copy this tree in, install it
#   scripts/macvm.sh sync [NAME]           copy this tree in again (after a change here)
#   scripts/macvm.sh test [NAME]           run the sandbox tests in the Mac
#   scripts/macvm.sh run [NAME] -- CMD...  run a command in the Mac, in its copy of the tree
#   scripts/macvm.sh shell [NAME]          a shell in the Mac
#   scripts/macvm.sh list                  the Macs this script made
#   scripts/macvm.sh down [NAME|--all]     stop and delete a Mac, or all of this script's
#
# NAME defaults to 1; the virtual machine is called entrabot-test-NAME. This script only ever
# touches machines with that prefix.
#
# The Mac gets a copy of the working tree without .env, .venv or the setup state, so no
# credential of this computer goes in. The repository is shared read-only, and nothing else
# of the host is: no clipboard, no other folder. A sandbox escape in the Mac reaches the Mac.
#
# ENTRABOT_MACVM_IMAGE picks the image (default: macOS 27). The first "up" downloads it,
# about 25 GB; later ones clone it in seconds. Needs Tart: brew install openai/tools/tart
set -euo pipefail

PREFIX="entrabot-test-"
IMAGE="${ENTRABOT_MACVM_IMAGE:-ghcr.io/cirruslabs/macos-golden-gate-base:latest}"
REPO="$(cd "$(dirname "$0")/.." && pwd -P)"
SHARE="/Volumes/My Shared Files/entrabot"
BOOT_SECONDS="${ENTRABOT_MACVM_BOOT_SECONDS:-300}"

die() { echo "macvm: $*" >&2; exit 1; }

usage() { sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

need_tart() {
  command -v tart >/dev/null 2>&1 ||
    die "Tart is not installed. Install it with: brew install openai/tools/tart"
}

# The virtual machine's name for NAME. Plain names only: it goes on a command line.
vm_name() {
  local name="${1-1}"
  case "$name" in
    "" | -* | *[!A-Za-z0-9_.-]* | *..*) die "'$name' is not a name (letters, digits, - _ . only)" ;;
  esac
  echo "${PREFIX}${name}"
}

mine() { tart list --source local --quiet 2>/dev/null | grep "^${PREFIX}" || true; }

exists() { mine | grep -qx "$1"; }

# Run a command in the Mac as its user, with the login shell's PATH (Homebrew).
guest() {
  local vm="$1"
  shift
  tart exec "$vm" /bin/zsh -lc "$*"
}

wait_for() {
  local vm="$1" waited=0
  until tart exec "$vm" /usr/bin/true >/dev/null 2>&1; do
    waited=$((waited + 3))
    [ "$waited" -ge "$BOOT_SECONDS" ] && die "$vm did not answer in ${BOOT_SECONDS}s; see $(log_of "$vm")"
    sleep 3
  done
}

log_of() { echo "${TMPDIR:-/tmp}/macvm-$1.log"; }

sync_tree() {
  local vm="$1"
  # Never the credentials or the setup state of this computer, and not its virtual environment.
  guest "$vm" "mkdir -p ~/entrabot && rsync -a --delete --exclude=.env --exclude=.venv \
--exclude=.entrabot-state.json --exclude=.entrabot --exclude=.git --exclude=site \
--exclude=__pycache__ --exclude=.pytest_cache --exclude=.ruff_cache \
'$SHARE/' ~/entrabot/"
}

install_tree() {
  local vm="$1"
  guest "$vm" 'cd ~/entrabot && py=$(command -v python3.13 || command -v python3.12 || true) &&
if [ -z "$py" ]; then brew install python@3.12 >/dev/null && py=$(command -v python3.12); fi &&
[ -x .venv/bin/python ] || "$py" -m venv .venv &&
.venv/bin/python -m pip install -q --upgrade pip && .venv/bin/python -m pip install -q -e ".[dev]" &&
.venv/bin/python --version && sw_vers -productVersion'
}

cmd_up() {
  local vm
  vm="$(vm_name "${1-1}")"
  if ! exists "$vm"; then
    echo "macvm: creating $vm from $IMAGE (the first time downloads about 25 GB)" >&2
    tart clone "$IMAGE" "$vm"
  fi
  if ! tart exec "$vm" /usr/bin/true >/dev/null 2>&1 || ! pgrep -f "tart run $vm " >/dev/null 2>&1; then
    echo "macvm: starting $vm" >&2
    nohup tart run "$vm" --no-graphics --no-clipboard --no-audio \
      "--dir=entrabot:${REPO}:ro" >"$(log_of "$vm")" 2>&1 &
  fi
  wait_for "$vm"
  sync_tree "$vm"
  install_tree "$vm"
  echo "macvm: $vm is up. Next: scripts/macvm.sh test ${1-1}   or   scripts/macvm.sh down ${1-1}" >&2
}

cmd_sync() {
  local vm
  vm="$(vm_name "${1-1}")"
  sync_tree "$vm"
  install_tree "$vm"
}

cmd_test() {
  local vm
  vm="$(vm_name "${1-1}")"
  sync_tree "$vm"
  guest "$vm" 'cd ~/entrabot && .venv/bin/python -m pytest tests/sandbox -q -rs'
}

cmd_run() {
  local vm="${1-}"
  case "$vm" in
    --) vm=1 ;;
    *) shift || true ;;
  esac
  [ "${1-}" = "--" ] && shift
  [ "$#" -gt 0 ] || die "run needs a command after --"
  vm="$(vm_name "$vm")"
  guest "$vm" "cd ~/entrabot && $*"
}

cmd_shell() {
  local vm
  vm="$(vm_name "${1-1}")"
  tart exec -i -t "$vm" /bin/zsh -l
}

cmd_down() {
  local vm
  if [ "${1-}" = "--all" ]; then
    for vm in $(mine); do
      tart stop "$vm" >/dev/null 2>&1 || true
      tart delete "$vm"
      echo "macvm: deleted $vm" >&2
    done
    return
  fi
  [ "$#" -eq 0 ] || [ -n "$1" ] || die "'' is not a name"
  vm="$(vm_name "${1-1}")"
  tart stop "$vm" >/dev/null 2>&1 || true
  tart delete "$vm"
  rm -f "$(log_of "$vm")"
  echo "macvm: deleted $vm" >&2
}

[ "$#" -gt 0 ] || usage
action="$1"
shift
case "$action" in
  up | sync | test | run | shell | down | list) ;;
  *) usage ;;
esac
need_tart
case "$action" in
  up) cmd_up "$@" ;;
  sync) cmd_sync "$@" ;;
  test) cmd_test "$@" ;;
  run) cmd_run "$@" ;;
  shell) cmd_shell "$@" ;;
  down) cmd_down "$@" ;;
  list) mine ;;
esac
