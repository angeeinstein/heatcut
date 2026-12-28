#!/usr/bin/env bash
# Install or update HeatCut with one command, on a clean Debian 13 (PC, VM or container):
#
#   curl -fsSL https://raw.githubusercontent.com/angeeinstein/heatcut/main/install.sh | bash
#
# Not installed yet: clones the repository, installs the toolchain, asks for the time zone
# (./heatcut setup) and applies everything (./heatcut apply).
# Already installed: gets the newest version and applies it (./heatcut update).
#
# Run it as your normal user (sudo is used where needed), or as root where there is no other
# account. Always use the same account: the checkout is in its home folder.
#
# Environment overrides:
#   HC_DIR     checkout location (default: ~/heatcut)
#   HC_REPO    clone URL (default: the GitHub repository)
#   HC_BRANCH  branch to track (default: main; saved in config/local.yml)
set -euo pipefail

DIR="${HC_DIR:-$HOME/heatcut}"
REPO="${HC_REPO:-https://github.com/angeeinstein/heatcut.git}"
BRANCH="${HC_BRANCH:-main}"

die() { echo "heatcut install: $*" >&2; exit 1; }

(($# == 0)) || die "unknown option '$1' (there are none; settings are in config/local.yml)"
# Only an explicit HC_BRANCH is saved; otherwise config/local.yml keeps its branch.
[[ -z "${HC_BRANCH:-}" ]] || export HC_BRANCH

# Before anything is installed. The playbook checks again.
# shellcheck source=/dev/null
os="$(. /etc/os-release 2>/dev/null && echo "${ID:-} ${VERSION_ID:-}" || true)"
[[ "$os" == "debian 13" ]] || die "this needs Debian 13 (Trixie); found: ${os:-an unknown system}"

# When piped from curl, stdin is this script: questions must read the terminal.
interactive() {
  if { : </dev/tty; } 2>/dev/null; then "$@" </dev/tty; else "$@"; fi
}

if ! command -v git >/dev/null; then
  sudo=()
  if [[ $EUID -ne 0 ]]; then
    command -v sudo >/dev/null ||
      die "sudo is missing. As root, run: apt-get install sudo && adduser $(id -un) sudo   then log in again"
    sudo=(sudo)
  fi
  "${sudo[@]}" apt-get update ||
    die "could not get Debian's package lists (see above). Check the internet connection and the clock ($(date))"
  "${sudo[@]}" apt-get install -y git ca-certificates
fi

if [[ ! -e "$DIR" ]]; then
  echo "Cloning $REPO ($BRANCH) into $DIR"
  git clone --branch "$BRANCH" "$REPO" "$DIR"
  cd "$DIR"
  interactive ./heatcut setup
  interactive ./heatcut apply
  exit 0
fi

[[ -d "$DIR/.git" ]] || die "$DIR exists but is not a Git checkout; move it away or set HC_DIR"
cd "$DIR"
echo "Found $DIR: getting the newest version and applying it."
interactive ./heatcut setup
interactive ./heatcut update
