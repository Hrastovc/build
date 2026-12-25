#!/bin/bash
set -euo pipefail
[[ $EUID == 0 && $# == 4 ]]
work=$(realpath -- "$1")
build_uid=$2
build_gid=$3
recipe=$(realpath -- "$4")
[[ "$build_uid" =~ ^[1-9][0-9]*$ && "$build_gid" =~ ^[0-9]+$ ]]
[[ "$work" != *,* && "$recipe" != *,* ]]
swap_kib=$(awk '$1 == "SwapTotal:" {print $2}' /proc/meminfo)
if (( swap_kib < 16 * 1024 * 1024 )); then
	printf '%s\n' 'The Firefox build needs 16 GiB of active swap.' >&2
	exit 1
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
container="armbian-vita-firefox-$stamp"
image=armbian-vita-firefox:153.9.0esr-vita1
started=no
cleanup() {
	local result=$?
	trap - EXIT INT TERM
	if [[ "$started" == yes ]] && [[ $(docker inspect --format '{{.State.Running}}' "$container" 2>/dev/null || true) == true ]]; then
		docker stop --time 30 "$container" >/dev/null
	fi
	local log
	for log in "$work"/docker-build-"$stamp".log "$work"/firefox-build-"$stamp".log; do
		[[ ! -f "$log" ]] || chown "$build_uid:$build_gid" "$log"
	done
	exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
docker build --file "$recipe/firefox/Dockerfile" --build-arg "BUILD_UID=$build_uid" \
	--build-arg "BUILD_GID=$build_gid" --tag "$image" "$recipe" \
	2>&1 | tee "$work/docker-build-$stamp.log"
started=yes
docker run --rm --name "$container" --cpus=4 --memory=16g --memory-swap=32g \
	--mount "type=bind,src=$work,dst=/work" "$image" \
	2>&1 | tee "$work/firefox-build-$stamp.log"
