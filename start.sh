#!/bin/sh
set -eu

project_dir=$(CDPATH='' cd -P "$(dirname "$0")" && pwd)
qq_python=${QQ_CHAT_PYTHON:-python3}

if ! command -v "$qq_python" >/dev/null 2>&1 ||
   ! "$qq_python" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; then
    printf '%s\n' '需要 Python 3.12 或更新版本。可用 QQ_CHAT_PYTHON 指定 Python 的路径。' >&2
    exit 1
fi

PYTHONPATH="$project_dir${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec "$qq_python" -P -m qq_chat_viewer "$@"
