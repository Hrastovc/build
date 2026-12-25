#!/bin/bash
set -euo pipefail
recipe=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ $# == 1 && $(uname -m) == aarch64 && $EUID != 0 ]] || {
	printf '%s\n' 'Run as a regular ARM64 user: build-firefox.sh WORK_DIRECTORY' >&2
	exit 1
}
mkdir -p -- "$1"
work=$(cd -- "$1" && pwd -P)
exec 9> "$work/build.lock"
flock -n 9 || exit 1
available=$(df --output=avail -B1 "$work" | tail -1)
if (( available < 70 * 1024 * 1024 * 1024 )); then
	printf '%s\n' 'The Firefox build needs 70 GiB free.' >&2
	exit 1
fi
sudo bash "$recipe/firefox/run-container.sh" "$work" "$(id -u)" "$(id -g)" "$recipe"
