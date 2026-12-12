#!/usr/bin/env bash
# Set up a fresh clone of ha-harness: uv, a suitable Python, and the project's
# virtual environment, asking before it installs anything.
#
#   scripts/setup.sh           interactive: asks before each install
#   scripts/setup.sh --yes     answer yes to every question (for CI, containers)
#   scripts/setup.sh --check   only report what is missing; install nothing
#
# Works on Linux and macOS (Windows: use WSL). Needs only bash and either curl
# or wget; it installs the rest.

# Sourcing this would run `exit` in your own shell and close your terminal, and
# a script can't change its parent shell's environment anyway. Say so, safely.
if [ "${BASH_SOURCE[0]:-}" != "$0" ]; then
  echo "Run this script rather than sourcing it:  scripts/setup.sh" >&2
  echo "It offers to open a shell with the virtual environment active at the end." >&2
  # shellcheck disable=SC2317  # `return` only works when sourced, `exit` when run
  return 1 2>/dev/null || exit 1
fi

set -euo pipefail

# What the project needs. PYTHON_MIN must match requires-python in pyproject.toml
# (the script checks that it does, so the two can't drift apart quietly).
PYTHON_MIN="3.14.2"
PYTHON_SERIES="3.14"
MIN_FREE_MB=3000

ASSUME_YES=0
CHECK_ONLY=0

# A patient uv for a slow or patchy connection (a train, say); the caller can
# still override either.
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
export UV_HTTP_RETRIES="${UV_HTTP_RETRIES:-5}"

# ---------------------------------------------------------------- output ----

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GREEN=$'\033[32m'
  YELLOW=$'\033[33m'; BLUE=$'\033[34m'; RESET=$'\033[0m'
else
  BOLD=""; DIM=""; RED=""; GREEN=""; YELLOW=""; BLUE=""; RESET=""
fi

step() { printf '\n%s==>%s %s%s%s\n' "$BLUE" "$RESET" "$BOLD" "$*" "$RESET"; }
ok()   { printf '  %s✓%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '  %s!%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
info() { printf '    %s%s%s\n' "$DIM" "$*" "$RESET"; }
die()  { printf '\n%sError:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

usage() {
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
}

# ------------------------------------------------------------- questions ----

# ask "question" -> 0 for yes, 1 for no. Never hangs: with no terminal and no
# --yes it stops and says how to carry on.
ask() {
  local question=$1 reply
  if [ "$ASSUME_YES" -eq 1 ]; then
    printf '  %s? %s [y/N] y (--yes)%s\n' "$YELLOW" "$question" "$RESET"
    return 0
  fi
  if [ ! -t 0 ]; then
    die "$question
    There is no terminal to ask on. Re-run with --yes to allow it, or install it yourself and re-run."
  fi
  while true; do
    printf '  %s? %s%s [y/N] ' "$YELLOW" "$question" "$RESET"
    read -r reply || return 1
    case "$reply" in
      [Yy] | [Yy][Ee][Ss]) return 0 ;;
      "" | [Nn] | [Nn][Oo]) return 1 ;;
      *) echo "    Please answer y or n." ;;
    esac
  done
}

# Stop here for a missing thing the user declined (or --check) to install.
need() {
  local what=$1 how=$2
  if [ "$CHECK_ONLY" -eq 1 ]; then
    MISSING+=("$what")
    warn "missing: $what"
    return 1
  fi
  die "$what is required and wasn't installed.
    $how"
}

MISSING=()
INSTALLER=""
DOWNLOAD=""

have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------- system ----

# "major.minor.patch" -> a number that compares correctly with -ge.
version_num() {
  local IFS=.
  # shellcheck disable=SC2086
  set -- $1
  printf '%d%03d%03d' "${1:-0}" "${2:-0}" "${3:-0}"
}

version_ge() { [ "$(version_num "$1")" -ge "$(version_num "$2")" ]; }

detect_platform() {
  OS=$(uname -s)
  ARCH=$(uname -m)
  case "$OS" in
    Linux | Darwin) ;;
    MINGW* | MSYS* | CYGWIN*) die "Native Windows isn't supported. Use WSL: https://learn.microsoft.com/windows/wsl/install" ;;
    *) die "Unsupported system: $OS. This script supports Linux and macOS." ;;
  esac
  case "$ARCH" in
    x86_64 | amd64 | aarch64 | arm64) ;;
    *) warn "Untested CPU architecture: $ARCH. Home Assistant publishes wheels mainly for x86_64 and arm64, so the install may need a compiler." ;;
  esac
  if [ "$OS" = Linux ] && [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    DISTRO=$(. /etc/os-release && printf '%s' "${PRETTY_NAME:-${NAME:-Linux}}")
  elif [ "$OS" = Darwin ]; then
    DISTRO="macOS $(sw_vers -productVersion 2>/dev/null || echo)"
  else
    DISTRO=$OS
  fi
}

# What a package manager calls a thing we need ("curl", "compiler", "pyheaders").
# Empty when that manager has no such package (or we don't know it).
pkg_for() {
  case "$2" in
    curl) echo curl ;;
    compiler)
      case "$1" in
        apt-get) echo build-essential ;;
        dnf | zypper) echo gcc-c++ ;;
        pacman) echo base-devel ;;
        apk) echo build-base ;;
      esac
      ;;
    pyheaders)
      case "$1" in
        apt-get) echo python3-dev ;;
        dnf | zypper) echo python3-devel ;;
      esac
      ;;
  esac
}

# The install command for a generic need, using whichever package manager is
# here, or nothing if we don't know the system. Linux needs root for this, so
# the command is offered to the user, never assumed.
pkg_install_cmd() {
  local need=$1 manager pkg sudo=""
  if [ "$(id -u)" -ne 0 ] && have sudo; then
    sudo="sudo "
  fi
  for manager in brew apt-get dnf pacman zypper apk; do
    have "$manager" || continue
    pkg=$(pkg_for "$manager" "$need")
    [ -n "$pkg" ] || continue
    case "$manager" in
      brew) echo "brew install $pkg" ;;
      apt-get) echo "${sudo}apt-get update && ${sudo}apt-get install -y $pkg" ;;
      dnf) echo "${sudo}dnf install -y $pkg" ;;
      pacman) echo "${sudo}pacman -S --noconfirm --needed $pkg" ;;
      zypper) echo "${sudo}zypper install -y $pkg" ;;
      apk) echo "${sudo}apk add $pkg" ;;
    esac
    return
  done
}

check_disk_space() {
  local free_mb
  free_mb=$(df -Pm . 2>/dev/null | awk 'NR==2 {print $4}') || return 0
  [ -n "$free_mb" ] || return 0
  if [ "$free_mb" -lt "$MIN_FREE_MB" ]; then
    warn "Only ${free_mb} MB free here; Python and Home Assistant's dependencies need about ${MIN_FREE_MB} MB."
    ask "Carry on anyway?" || die "Free up some space and re-run."
  else
    ok "disk space: ${free_mb} MB free"
  fi
}

# -------------------------------------------------------------- download ----

# A downloader for the uv installer. Offer to install curl if there is neither.
ensure_downloader() {
  if have curl; then
    DOWNLOAD="curl -fsSL --retry 5 --retry-delay 3 --retry-connrefused"
    ok "curl found"
    return
  fi
  if have wget; then
    DOWNLOAD="wget -qO- --tries=5 --waitretry=3"
    ok "wget found"
    return
  fi
  warn "Neither curl nor wget is installed; one is needed to fetch uv."
  local cmd
  cmd=$(pkg_install_cmd curl || true)
  if [ -z "$cmd" ]; then
    need "curl or wget" "Install one with your package manager and re-run."
    return 1
  fi
  [ "$CHECK_ONLY" -eq 1 ] && { need "curl or wget" "Run: $cmd"; return 1; }
  info "$cmd"
  if ask "Install curl with the command above?"; then
    bash -c "$cmd"
    have curl || die "curl still isn't available after the install."
    DOWNLOAD="curl -fsSL --retry 5 --retry-delay 3 --retry-connrefused"
    ok "curl installed"
  else
    need "curl or wget" "Run: $cmd"
  fi
}

# ------------------------------------------------------------------- uv -----

# Put the places the uv installer uses on PATH for this run, so a uv that is
# installed but not on PATH (a fresh shell hasn't reloaded) is still found.
add_uv_paths() {
  local dir
  for dir in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
    [ -n "$dir" ] && [ -d "$dir" ] && case ":$PATH:" in *":$dir:"*) ;; *) PATH="$dir:$PATH" ;; esac
  done
  export PATH
}

ensure_uv() {
  add_uv_paths
  if have uv; then
    ok "uv found: $(uv --version)"
    return
  fi
  warn "uv isn't installed. It manages Python and the project's virtual environment."
  info "Install: curl -LsSf https://astral.sh/uv/install.sh | sh   (puts uv in ~/.local/bin, no root needed)"
  info "Or yourself: https://docs.astral.sh/uv/getting-started/installation/"
  if [ "$CHECK_ONLY" -eq 1 ]; then
    need "uv" "Install it from https://docs.astral.sh/uv/getting-started/installation/"
    return 1
  fi
  ask "Download and run uv's official installer now?" ||
    need "uv" "Install it from https://docs.astral.sh/uv/getting-started/installation/ and re-run."
  ensure_downloader
  # Download first, then run: a dropped connection can't leave half a script running.
  INSTALLER=$(mktemp)
  trap 'rm -f "$INSTALLER"' EXIT
  $DOWNLOAD https://astral.sh/uv/install.sh >"$INSTALLER" ||
    die "Couldn't download the uv installer. Check your connection (or proxy) and re-run."
  [ -s "$INSTALLER" ] || die "The uv installer download was empty."
  sh "$INSTALLER" || die "The uv installer failed."
  add_uv_paths
  have uv || die "uv installed but isn't on PATH. Open a new shell, or add ~/.local/bin to PATH, then re-run."
  ok "uv installed: $(uv --version)"
}

# --------------------------------------------------------------- retrying ----

# Wording that means the network let us down rather than the machine or the
# package. Deliberately specific: build output mentions "ssl" and "timeout" in
# unrelated ways.
NETWORK_RE='connection reset|connection refused|connection closed|connection aborted|timed out|error decoding response body|error sending request|error reading a body|failed to extract archive|dns error|could not resolve|temporary failure in name|network is unreachable|tls handshake|ssl error|certificate verify|unexpected eof|incomplete message|broken pipe|failed to fetch|failed to download'

# What a compile failure looks like, as opposed to a download failure.
BUILD_RE='failed to build|fatal error:|error: command .* failed|Python\.h|No such file or directory: .(c\+\+|gcc|cc)|unable to execute'

RETRY_LOG=""

# run_retrying "what" command...: show the command's output, and if it fails
# because the network dropped, wait and try again (uv keeps what it has already
# downloaded, so each attempt gets further). Any other failure stops at once.
# The output of the last attempt stays in $RETRY_LOG for explain_failure.
run_retrying() {
  local label=$1 attempt=1 max=5 wait
  shift
  RETRY_LOG=$(mktemp)
  while true; do
    if "$@" 2>&1 | tee "$RETRY_LOG"; then
      rm -f "$RETRY_LOG"
      RETRY_LOG=""
      return 0
    fi
    if [ "$attempt" -lt "$max" ] && ! grep -qiE "$BUILD_RE" "$RETRY_LOG" && grep -qiE "$NETWORK_RE" "$RETRY_LOG"; then
      wait=$((attempt * 5))
      warn "${label}: the connection dropped (attempt ${attempt} of ${max}). Trying again in ${wait}s; what's already downloaded is kept."
      sleep "$wait"
      attempt=$((attempt + 1))
      continue
    fi
    return 1
  done
}

# Say what a failed run most likely means, from its output.
explain_failure() {
  local log=$1
  if grep -qiE "$BUILD_RE" "$log"; then
    warn "A dependency failed to compile."
    info "Check that a C++ compiler and Python headers are installed"
    info "(Debian/Ubuntu: build-essential python3-dev; Fedora: gcc-c++ python3-devel; macOS: xcode-select --install)."
    info "The compiler's own message is above."
  elif grep -qiE "$NETWORK_RE" "$log"; then
    warn "The connection kept dropping, so this is the network, not your machine."
    info "Re-run scripts/setup.sh when it's steadier: downloads already finished are cached and won't repeat."
    info "On a very slow link, allow longer: UV_HTTP_TIMEOUT=300 scripts/setup.sh"
  else
    warn "uv failed for a reason this script doesn't recognise; its own message is above."
  fi
}

# ---------------------------------------------------------------- python ----

# The path of a Python that meets the minimum, if uv can find one (a system
# Python, one uv installed earlier, or any it manages).
find_python() {
  uv python find ">=${PYTHON_MIN}" 2>/dev/null || true
}

ensure_python() {
  local found
  found=$(find_python)
  if [ -n "$found" ]; then
    ok "Python found: $found ($("$found" -c 'import platform; print(platform.python_version())'))"
    return
  fi
  warn "No Python ${PYTHON_MIN} or newer was found."
  info "Home Assistant needs it, and most systems ship an older one."
  info "uv can download a standalone ${PYTHON_SERIES} into ~/.local/share/uv/python. It doesn't touch the system Python."
  if [ "$CHECK_ONLY" -eq 1 ]; then
    need "Python >= ${PYTHON_MIN}" "Run: uv python install ${PYTHON_SERIES}"
    return 1
  fi
  ask "Download Python ${PYTHON_SERIES} with uv?" ||
    need "Python >= ${PYTHON_MIN}" "Run: uv python install ${PYTHON_SERIES}, then re-run."
  run_retrying "Downloading Python" uv python install "$PYTHON_SERIES" || {
    explain_failure "$RETRY_LOG"
    die "uv couldn't install Python ${PYTHON_SERIES}."
  }
  rm -f "$RETRY_LOG"
  found=$(find_python)
  [ -n "$found" ] || die "Python ${PYTHON_SERIES} installed, but it is older than ${PYTHON_MIN}. Try: uv python install ${PYTHON_MIN}"
  ok "Python installed: $found"
}

# -------------------------------------------------------------- compiler ----

# A few of Home Assistant's dependencies (pymicro-vad, pyspeex-noise) have no
# prebuilt wheel for Python 3.14, so uv compiles them: that needs a C++ compiler.
ensure_compiler() {
  local cxx found=""
  for cxx in c++ g++ clang++; do
    if have "$cxx"; then
      found=$cxx
      break
    fi
  done
  if [ -n "$found" ]; then
    # Python's build tooling looks for `c++`; point it at what we have.
    if [ "$found" != "c++" ]; then
      export CXX=$found
      case "$found" in
        g++) export CC=gcc ;;
        clang++) export CC=clang ;;
      esac
    fi
    ok "C++ compiler found: $found"
    return
  fi

  warn "No C++ compiler found."
  info "pymicro-vad and pyspeex-noise (voice dependencies of Home Assistant) have no prebuilt wheel"
  info "for Python ${PYTHON_SERIES} yet, so they're compiled when the environment is built."

  if [ "$OS" = Darwin ]; then
    if [ "$CHECK_ONLY" -eq 1 ]; then
      need "a C++ compiler" "Run: xcode-select --install"
      return 1
    fi
    info "Xcode's command line tools provide one: xcode-select --install"
    ask "Start the command line tools installer?" ||
      need "a C++ compiler" "Run: xcode-select --install, then re-run."
    xcode-select --install 2>/dev/null || true
    die "Finish the installer window that just opened, then re-run this script."
  fi

  local cmd
  cmd=$(pkg_install_cmd compiler || true)
  if [ -z "$cmd" ]; then
    need "a C++ compiler" "Install g++ (Debian/Ubuntu: build-essential; Fedora: gcc-c++; Arch: base-devel; Alpine: build-base) and re-run."
    return 1
  fi
  if [ "$CHECK_ONLY" -eq 1 ]; then
    need "a C++ compiler" "Run: $cmd"
    return 1
  fi
  info "$cmd"
  info "(this installs system packages and may ask for your password)"
  if ask "Install a C++ compiler with the command above?"; then
    bash -c "$cmd" || die "The compiler install failed. Run the command above yourself, then re-run."
    hash -r
    for cxx in c++ g++ clang++; do
      if have "$cxx"; then
        found=$cxx
        break
      fi
    done
    [ -n "$found" ] || die "The install finished but there's still no C++ compiler on PATH."
    [ "$found" = "c++" ] || { export CXX=$found; }
    ok "C++ compiler installed: $found"
  else
    need "a C++ compiler" "Run: $cmd"
  fi
}

# Building those extensions also needs Python's headers (Python.h). uv's own
# downloaded Pythons include them; a distribution's Python often doesn't.
ensure_python_headers() {
  local py include
  py=$(find_python)
  [ -n "$py" ] || return 0
  include=$("$py" -c 'import sysconfig; print(sysconfig.get_paths()["include"])' 2>/dev/null) || return 0
  if [ -f "$include/Python.h" ]; then
    ok "Python headers present"
    return
  fi
  warn "$py has no Python.h, which compiling those dependencies needs."
  info "uv can download its own Python ${PYTHON_SERIES} (with headers) and use that instead."
  if [ "$CHECK_ONLY" -eq 1 ]; then
    MISSING+=("Python headers")
    return
  fi
  ask "Use a uv-managed Python ${PYTHON_SERIES} for this project?" ||
    die "Install your distribution's Python development package (python3-dev / python3-devel) and re-run."
  run_retrying "Downloading Python" uv python install "$PYTHON_SERIES" || {
    explain_failure "$RETRY_LOG"
    die "uv couldn't install Python ${PYTHON_SERIES}."
  }
  rm -f "$RETRY_LOG"
  export UV_PYTHON_PREFERENCE=only-managed
  ok "using uv's own Python ${PYTHON_SERIES}"
}

# ---------------------------------------------------------------- project ---

check_project_root() {
  [ -f pyproject.toml ] && [ -d harness ] ||
    die "This doesn't look like an ha-harness checkout (no pyproject.toml and harness/ in $(pwd))."
  # The script's idea of the minimum must match the project's.
  local declared
  declared=$(sed -n 's/^requires-python *= *">=\([0-9.]*\)".*/\1/p' pyproject.toml | head -n1)
  if [ -n "$declared" ] && [ "$declared" != "$PYTHON_MIN" ]; then
    warn "pyproject.toml asks for Python >= ${declared}, but this script checks for ${PYTHON_MIN}. Using ${declared}."
    PYTHON_MIN=$declared
  fi
}

sync_environment() {
  if [ "$CHECK_ONLY" -eq 1 ]; then
    if [ -d .venv ]; then
      ok "virtual environment present (.venv)"
    else
      # need records the gap and returns 1; || true keeps set -e from leaving
      # before the summary prints, and the return below reports all-clear.
      need "the virtual environment (.venv)" "Run scripts/setup.sh to create it" || true
    fi
    return 0
  fi
  if [ -d .venv ]; then
    info ".venv exists; bringing it up to date."
  fi
  # --locked: install exactly what uv.lock says, and fail loudly if the lock is
  # out of step with pyproject.toml rather than quietly re-resolving.
  if ! run_retrying "Installing dependencies" uv sync --locked; then
    explain_failure "$RETRY_LOG"
    rm -f "$RETRY_LOG"
    die "Couldn't create the virtual environment."
  fi
  ok "dependencies installed into .venv"
  if [ -d .git ] || [ -f .git ]; then
    # Installing hooks changes the repository's .git, so it asks like every
    # other install here does.
    if ask "Install the pre-commit hooks (ruff on every commit)?"; then
      uv run --no-sync pre-commit install >/dev/null &&
        ok "pre-commit hooks installed (ruff on every commit)"
    else
      info "Skipped; install them any time with: uv run pre-commit install"
    fi
  fi
}

verify() {
  step "Checking that it works"
  if uv run --no-sync harness --help >/dev/null 2>&1; then
    ok "the harness command runs"
  else
    die "The harness command failed to start. Try: uv run harness --help"
  fi
  local count
  count=$(uv run --no-sync harness profiles 2>/dev/null | grep -c . || true)
  if [ "${count:-0}" -gt 0 ]; then
    ok "${count} simulation profiles available"
  else
    warn "Couldn't list the simulation profiles; the install may be incomplete."
  fi
  if uv run --no-sync python -c "import homeassistant, textual" >/dev/null 2>&1; then
    ok "Home Assistant and the terminal UI import cleanly"
  else
    die "Home Assistant or Textual failed to import. Try: uv sync --reinstall"
  fi
}

# ------------------------------------------------------------------ main ----

main() {
  while [ $# -gt 0 ]; do
    case "$1" in
      -y | --yes) ASSUME_YES=1 ;;
      --check) CHECK_ONLY=1 ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; die "Unknown option: $1" ;;
    esac
    shift
  done

  # Run from the repository root wherever the script is called from.
  cd "$(dirname "${BASH_SOURCE[0]}")/.."

  step "Looking at this machine"
  detect_platform
  ok "$DISTRO ($ARCH)"
  check_project_root
  [ "$CHECK_ONLY" -eq 1 ] || check_disk_space

  step "uv"
  ensure_uv || true

  if have uv; then
    step "Python ${PYTHON_MIN} or newer"
    ensure_python || true
    step "Build tools"
    ensure_compiler || true
    ensure_python_headers
  fi

  step "Virtual environment"
  if ! have uv; then
    warn "skipped: needs uv"
  elif [ "$CHECK_ONLY" -eq 0 ] || [ "${#MISSING[@]}" -eq 0 ]; then
    sync_environment
  else
    warn "skipped: needs the items above"
  fi

  if [ "$CHECK_ONLY" -eq 1 ]; then
    echo
    if [ "${#MISSING[@]}" -eq 0 ]; then
      printf '%sEverything needed is installed.%s Run scripts/setup.sh to finish the environment.\n' "$GREEN" "$RESET"
    else
      printf '%sMissing:%s %s\n' "$YELLOW" "$RESET" "${MISSING[*]}"
      echo "Run scripts/setup.sh to install them (it asks first)."
      exit 1
    fi
    exit 0
  fi

  verify
  finish
}

# The command that activates the venv in the user's own shell.
activate_hint() {
  case "$(basename "${SHELL:-bash}")" in
    fish) echo "source .venv/bin/activate.fish" ;;
    csh | tcsh) echo "source .venv/bin/activate.csh" ;;
    *) echo "source .venv/bin/activate" ;;
  esac
}

# Open the user's shell with the venv active, first running the terminal UI if
# asked. A script can't activate the venv in the shell that ran it, so start a
# new one: `exit` returns to where they were.
open_activated_shell() {
  local with_tui=$1 shell=${SHELL:-}
  [ -x "$shell" ] || shell=$(command -v bash)
  export VIRTUAL_ENV="$PWD/.venv" VIRTUAL_ENV_PROMPT="ha-harness"
  export PATH="$VIRTUAL_ENV/bin:$PATH"
  unset PYTHONHOME
  if [ "$with_tui" -eq 1 ]; then
    harness tui || warn "The terminal UI exited with an error."
  fi
  info "Now in $(basename "$shell") with the virtual environment active. Type 'exit' to leave it."
  exec "$shell" -i
}

# "Open the terminal UI (t), a shell (s), or neither (n)?" -> t, s or n.
# Enter means the UI. Anything else asks again.
choose_launch() {
  local reply
  while true; do
    printf '  %s? Open the terminal UI now (t), just a shell with the virtual environment active (s), or neither (n)?%s [T/s/n] ' "$YELLOW" "$RESET" >&2
    read -r reply || { echo n; return; }
    case "$reply" in
      "" | [Tt]*) echo t; return ;;
      [Ss]*) echo s; return ;;
      [Nn]*) echo n; return ;;
      *) echo "    Please answer t, s or n." >&2 ;;
    esac
  done
}

finish() {
  printf '\n%sAll set.%s\n' "$GREEN$BOLD" "$RESET"
  case ":${ORIGINAL_PATH:-$PATH}:" in
    *":$HOME/.local/bin:"*) ;;
    *) [ -x "$HOME/.local/bin/uv" ] && info "uv lives in ~/.local/bin; a new shell may need it on PATH to find uv." ;;
  esac

  # Only offer a shell to someone at a terminal who hasn't said --yes (which
  # means unattended): never block a script or CI job on it.
  if [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ] && [ -t 1 ]; then
    echo
    case "$(choose_launch)" in
      t) open_activated_shell 1 ;;
      s) open_activated_shell 0 ;;
    esac
  fi

  echo
  echo "  To activate it in your shell:   $(activate_hint)"
  echo "  Then:"
  echo "      harness tui                  the terminal UI"
  echo "      harness new --name dev       a bare instance"
  echo "      harness --help               every command"
  info "Without activating, put 'uv run' in front of any of them."
}

ORIGINAL_PATH=$PATH
main "$@"
