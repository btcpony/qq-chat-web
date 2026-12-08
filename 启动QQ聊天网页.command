#!/bin/sh
set -eu

project_dir=$(CDPATH='' cd -P "$(dirname "$0")" && pwd)
exec /bin/sh "$project_dir/start.sh" "$@"
