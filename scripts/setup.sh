#!/usr/bin/env bash
# Sets up Clinic Dictation from source on macOS or Linux.
#
#   scripts/setup.sh            check prerequisites, install Python and Node packages
#   scripts/setup.sh --cuda     also the CUDA libraries for an NVIDIA GPU (Linux, ~1.2 GB)
#   scripts/setup.sh --tools    also download the HL7 FHIR validator (~150 MB)
#
# Speech models download on first use (see README, "Speech backends"). Nothing here
# needs administrator rights; missing system tools are listed with how to install them.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CUDA=0
TOOLS=0
for arg in "$@"; do
  case "$arg" in
    --cuda) CUDA=1 ;;
    --tools) TOOLS=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

case "$(uname -s)" in
  Darwin) OS=mac ;;
  Linux) OS=linux ;;
  *) echo "Use scripts/setup.ps1 on Windows." >&2; exit 2 ;;
esac
if [[ "$OS" == mac ]]; then
  TOOLS_DIR="$HOME/Library/Application Support/clinic-dictation/tools"
else
  TOOLS_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/clinic-dictation/tools"
fi

missing=()
need() { # need <command> <mac install> <linux install>
  if ! command -v "$1" >/dev/null 2>&1; then
    if [[ "$OS" == mac ]]; then missing+=("$1: $2"); else missing+=("$1: $3"); fi
  fi
}
need uv "brew install uv" "curl -LsSf https://astral.sh/uv/install.sh | sh"
need node "install nvm, then: nvm install (uses .nvmrc)" "install nvm, then: nvm install (uses .nvmrc)"
need ollama "brew install ollama" "curl -fsSL https://ollama.com/install.sh | sh"
need gs "brew install ghostscript" "sudo apt install ghostscript   (Fedora: sudo dnf install ghostscript)"
java_ok=0
for j in "${JAVA_HOME:-/nonexistent}/bin/java" /opt/homebrew/opt/openjdk@*/bin/java /usr/lib/jvm/*/bin/java "$(command -v java || true)"; do
  if [[ -x "$j" ]] && "$j" -version 2>&1 | grep -Eq 'version "(1[7-9]|[2-9][0-9])'; then java_ok=1; break; fi
done
if [[ "$java_ok" == 0 ]]; then
  if [[ "$OS" == mac ]]; then missing+=("java 17+: brew install openjdk@21")
  else missing+=("java 17+: sudo apt install openjdk-21-jre-headless"); fi
fi

if (( ${#missing[@]} )); then
  echo "Missing prerequisites:"
  printf '  - %s\n' "${missing[@]}"
  if ! command -v uv >/dev/null || ! command -v node >/dev/null; then
    echo "uv and node are needed to continue." >&2
    exit 1
  fi
  echo "Continuing with what is there; install the rest before recording or exporting."
fi

echo "== Python engine =="
extras=()
[[ "$CUDA" == 1 ]] && extras+=(--extra cuda)
(cd "$ROOT/sidecar" && uv sync "${extras[@]}")
(cd "$ROOT/eval" && uv sync)

echo "== App =="
(cd "$ROOT/app" && npm ci)

if [[ "$TOOLS" == 1 ]]; then
  echo "== Export tools =="
  mkdir -p "$TOOLS_DIR"
  if [[ ! -f "$TOOLS_DIR/validator_cli.jar" ]]; then
    curl -fL -o "$TOOLS_DIR/validator_cli.jar" \
      https://github.com/hapifhir/org.hl7.fhir.core/releases/download/7.0.3/validator_cli.jar
  fi
  [[ -x "$TOOLS_DIR/verapdf/verapdf" ]] ||
    echo "veraPDF: run the installer from https://verapdf.org/software/ into $TOOLS_DIR/verapdf"
fi

cat <<EOF

Done. Next:
  ollama serve            (once per session)
  ollama pull qwen3:8b    (first time only, ~5.2 GB)
  cd app && npm run dev
EOF
