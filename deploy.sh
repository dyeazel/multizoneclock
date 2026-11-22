#!/bin/bash
# Copies big board onto a CircuitPython drive: the shared src/ plus the overlay for one board
# (boards/<board>/: hardware.py, appconfig.py, settings.toml, fonts, libs, ...). Additive: it
# never deletes anything on the drive, and never overwrites the drive's secrets.py.
#
# Usage: ./deploy.sh <board> [--volume /Volumes/CIRCUITPY] [--dry-run]
#   <board>  one of the folders in boards/: matrixportal_m4, pyportal
set -euo pipefail

cd "$(dirname "$0")"

BOARD=""
VOLUME="/Volumes/CIRCUITPY"
DRY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --volume) VOLUME="$2"; shift 2 ;;
    --dry-run) DRY="-n"; shift ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) BOARD="$1"; shift ;;
  esac
done

if [ -z "$BOARD" ] || [ ! -d "boards/$BOARD" ]; then
  echo "usage: ./deploy.sh <board> [--volume DIR] [--dry-run]" >&2
  echo "boards: $(ls boards | tr '\n' ' ')" >&2
  exit 2
fi
[ -d "$VOLUME" ] || { echo "no drive at $VOLUME" >&2; exit 1; }

# shellcheck disable=SC1090
. "boards/$BOARD/board.conf"

# 1. Is this really that board? (boot_out.txt is written by CircuitPython at every boot.)
BOOT="$VOLUME/boot_out.txt"
[ -f "$BOOT" ] || { echo "$BOOT not found: is $VOLUME a CircuitPython drive?" >&2; exit 1; }
FOUND_ID=$(sed -n 's/^Board ID://p' "$BOOT" | tr -d '\r')
FOUND_CP=$(sed -n 's/^Adafruit CircuitPython \([0-9][0-9.]*\).*/\1/p' "$BOOT" | head -1)
echo "drive: $VOLUME  board: ${FOUND_ID:-?}  CircuitPython: ${FOUND_CP:-?}"
if [ "$FOUND_ID" != "$BOARD_ID" ]; then
  echo "REFUSING: this drive is a '$FOUND_ID' but you asked for '$BOARD_ID'." >&2
  exit 1
fi
if [ "${FOUND_CP%%.*}" != "$EXPECTED_CP_MAJOR" ]; then
  echo "WARNING: boards/$BOARD is built for CircuitPython $EXPECTED_CP_MAJOR.x, the drive has $FOUND_CP." >&2
  echo "         (.mpy libraries are not compatible across major versions.)" >&2
fi

# 2. Copy: shared code first, then the board's overlay on top. --checksum: copy only files whose
# contents differ (FAT timestamps never match), so unchanged libraries aren't rewritten and the
# board isn't auto-reloaded for them.
RS=(-rtc --no-perms --no-owner --no-group --itemize-changes --exclude .DS_Store --exclude '._*' --exclude __pycache__ --exclude .vscode)
[ -n "$DRY" ] && echo "(dry run: nothing will be written)"
rsync $DRY "${RS[@]}" --exclude boot_out.txt --exclude secrets.py src/ "$VOLUME/"

# Files that are per physical device (listed in board.conf as KEEP_IF_PRESENT, e.g. the Matrix's
# appconfig.py: device_name, rbg, aux_zones differ per clock) are copied only if the drive has none.
KEEP_ARGS=()
for f in ${KEEP_IF_PRESENT:-}; do
  if [ -f "$VOLUME/$f" ]; then
    KEEP_ARGS+=(--exclude "/$f")
    echo "keeping the drive's existing $f (per-device)"
  fi
done
rsync $DRY "${RS[@]}" ${KEEP_ARGS[@]+"${KEEP_ARGS[@]}"} --exclude board.conf --exclude requirements.txt "boards/$BOARD/" "$VOLUME/"

# 3. secrets.py is per device: create it from the example only if the drive has none.
if [ ! -f "$VOLUME/secrets.py" ]; then
  if [ -n "$DRY" ]; then
    echo "would create $VOLUME/secrets.py from secrets.example.py"
  else
    cp secrets.example.py "$VOLUME/secrets.py"
    echo "created $VOLUME/secrets.py from secrets.example.py: EDIT IT (WiFi login etc.)"
  fi
fi

# 4. Libraries the board needs in /lib that neither the drive nor the overlay has.
missing=""
while IFS= read -r lib; do
  case "$lib" in ''|\#*) continue ;; esac
  if [ ! -e "$VOLUME/lib/$lib" ] && [ ! -e "$VOLUME/lib/$lib.mpy" ] && [ ! -e "$VOLUME/lib/$lib.py" ] \
     && [ ! -e "boards/$BOARD/lib/$lib" ] && [ ! -e "boards/$BOARD/lib/$lib.mpy" ]; then
    missing="$missing $lib"
  fi
done < "boards/$BOARD/requirements.txt"
if [ -n "$missing" ]; then
  echo "MISSING in $VOLUME/lib (install from the CircuitPython $EXPECTED_CP_MAJOR.x bundle):$missing" >&2
  exit 3
fi
echo "done."
