#!/bin/bash
# Compatibility entry point: SRC_DIR DST_DIR [STAGE_DIR].
set -eu
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  echo 'usage: cr3-to-jpeg.sh SRC_DIR DST_DIR [STAGE_DIR]' >&2
  exit 2
fi
script_dir="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
if [ "$#" -eq 3 ]; then
  exec "${CR3_PYTHON:-python3}" "$script_dir/cr3-to-jpeg.py" "$1" "$2" --stage "$3"
fi
exec "${CR3_PYTHON:-python3}" "$script_dir/cr3-to-jpeg.py" "$1" "$2"
