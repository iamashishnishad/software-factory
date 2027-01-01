#!/usr/bin/env bash
# Sets up Software Factory: packages, database, sandbox image and the demo repo.
# Safe to run again. It installs no system programs; it tells you what is missing.
#
#   ./install.sh                                in a copy of the repository
#   curl -fsSL <raw link to this file> | bash   makes the copy first, in ./software-factory
set -euo pipefail

REPO_URL=https://github.com/iamashishnishad/software-factory.git

say() { printf '\n==> %s\n' "$*"; }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

missing=0
need() { # command, how to install it
  command -v "$1" >/dev/null 2>&1 && return
  printf '  missing: %-7s %s\n' "$1" "$2" >&2
  missing=1
}

is_copy() { [ -f "$1/factory/cli.py" ] && [ -f "$1/docker-compose.yml" ]; }

main() {
  say "Checking your computer"
  need git "https://git-scm.com/downloads"
  need make "macOS: xcode-select --install   Ubuntu: sudo apt install make"
  need uv "curl -LsSf https://astral.sh/uv/install.sh | sh"
  need docker "https://docs.docker.com/get-docker/"
  [ "$missing" = 0 ] || stop "install the programs above, then run this again."
  docker compose version >/dev/null 2>&1 ||
    stop "Docker Compose is missing. See https://docs.docker.com/compose/install/"
  local problem
  if ! problem=$(docker info 2>&1 >/dev/null); then
    case "$problem" in
      *"permission denied"*)
        stop "your user may not use Docker. Run: sudo usermod -aG docker \$USER   then log out and in again." ;;
      *) stop "Docker is not running. Start Docker Desktop (on Linux: sudo systemctl start docker), then run this again." ;;
    esac
  fi
  echo "  ok"

  local here
  here=$(dirname "${BASH_SOURCE[0]:-./x}")
  if is_copy "$here"; then
    cd "$here"
  elif ! is_copy .; then
    if ! is_copy software-factory; then
      [ ! -e software-factory ] || stop "./software-factory exists but is not a copy of this project."
      say "Downloading to $PWD/software-factory"
      git clone --quiet "$REPO_URL" software-factory
    fi
    cd software-factory
  fi

  # On macOS, Docker often may not read these folders, so keep the work folder outside them.
  if [ "$(uname)" = Darwin ] && ! grep -qs '^FACTORY_WORK_ROOT=' .env; then
    case "$(pwd -P)/" in
      "$HOME"/Documents/* | "$HOME"/Desktop/* | "$HOME"/Downloads/*)
        printf '\nFACTORY_WORK_ROOT=%s/.software-factory/work\n' "$HOME" >>.env
        say "Work folder set to ~/.software-factory/work in .env (macOS can block Docker here)" ;;
    esac
  fi

  say "Installing packages, database and sandbox (a few minutes the first time)"
  if ! make setup </dev/null; then
    say "Setup failed. Looking for the cause"
    uv run factory doctor || true
    exit 1
  fi
  if [ ! -e var/repos/demo-api ]; then
    say "Adding the demo repo"
    make demo
  fi

  say "Checking the setup"
  uv run factory doctor
  printf '\nYour copy is in: %s\nNext: run "make ui" there, and open Claude Code in the same folder.\n' "$PWD"
}

main "$@"
