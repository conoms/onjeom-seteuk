#!/bin/sh
# Prepares this computer for the skill. Administrator rights are not needed.
#   First run: puts Python in ~/.seteuk-harness/python
#   Every run: scripts/setup.py checks the packages and prints the paths the skill uses
# Student files are never touched and nothing is uploaded.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
base="$HOME/.seteuk-harness"
py="$base/python/bin/python3"
# A folder cloned with git uses the Python its developer already has.
if [ ! -x "$py" ] && [ -e "$here/../.git" ]; then exec python3 -I "$here/setup.py" "$@"; fi
if [ ! -x "$py" ]; then
  work="$base/tmp"
  why="Unknown error"
  trap 'code=$?; rm -rf "$work"; [ "$code" = 0 ] || echo "[FAILED] $why"' EXIT
  rm -rf "$work"
  mkdir -p "$work"
  case "$(uname -s)-$(uname -m)" in
    Darwin-arm64) name=aarch64-apple-darwin sum=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8 ;;
    Darwin-x86_64) name=x86_64-apple-darwin sum=f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0 ;;
    Linux-x86_64) name=x86_64-unknown-linux-gnu sum=ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7 ;;
    *) why="This computer is not supported"; exit 1 ;;
  esac
  echo "Downloading Python"
  why="Python download failed. Check the internet connection or whether the school network blocks github.com"
  curl -fsSL --retry 2 -o "$work/python.tar.gz" "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-$name-install_only_stripped.tar.gz"
  why="The downloaded Python file is damaged or was changed. Run setup again"
  if command -v shasum >/dev/null 2>&1; then got=$(shasum -a 256 "$work/python.tar.gz"); else got=$(sha256sum "$work/python.tar.gz"); fi
  [ "${got%% *}" = "$sum" ]
  rm -rf "$base/python"
  tar -xzf "$work/python.tar.gz" -C "$base"
fi
"$py" -I "$here/setup.py" "$@"
