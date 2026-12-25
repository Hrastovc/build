#!/bin/bash
set -euo pipefail

version=153.9.0esr-1~deb13u1
candidate="${version}+vita1"
source_dsc="firefox-esr_${version}.dsc"
test_patch=vita-rdd-rockchip.patch

[[ $(dpkg --print-architecture) == arm64 ]]
cd /work
record_build_result() {
	local build_result=$?
	printf '%s\n' "$build_result" > /work/last-build.exit
	local metric
	for metric in memory.events memory.peak memory.max memory.swap.max cpu.max; do
		if [[ -r "/sys/fs/cgroup/${metric}" ]]; then
			cat "/sys/fs/cgroup/${metric}" > "/work/last-build.${metric}" || true
		fi
	done
	return "$build_result"
}
trap record_build_result EXIT
apt-get source --download-only "firefox-esr=${version}"
gpgv --keyring /usr/share/keyrings/debian-keyring.gpg "$source_dsc"
python3 - <<'PY'
import hashlib
import json
from pathlib import Path
for item in json.loads(Path('/recipe/sources.json').read_text())['firefox']['files']:
    with Path(item['name']).open('rb') as stream:
        assert hashlib.file_digest(stream, 'sha256').hexdigest() == item['sha256'], item['name']
PY
dpkg-query -W -f='${binary:Package}\t${Version}\n' > build-dependencies.tsv

if [[ ! -d source ]]; then
	dpkg-source --extract "$source_dsc" source
fi
cd source
current=$(dpkg-parsechangelog --show-field Version)
[[ "$current" == "$version" || "$current" == "$candidate" ]]

if [[ ! -f "debian/patches/${test_patch}" ]]; then
	install -m644 /recipe/firefox-rdd-rockchip.patch "debian/patches/${test_patch}"
	printf '\n%s\n' "$test_patch" >> debian/patches/series
	QUILT_PATCHES=debian/patches quilt push
fi
QUILT_PATCHES=debian/patches quilt applied | sed 's@.*/@@' | grep -Fxq "$test_patch"
cmp /recipe/firefox-rdd-rockchip.patch "debian/patches/${test_patch}"
python3 - <<'PY'
import hashlib
import json
from pathlib import Path
for name, expected in json.loads(Path('/recipe/sources.json').read_text())['firefox']['patched_files'].items():
    assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == expected, name
PY
if [[ "$current" == "$version" ]]; then
	DEBFULLNAME='RG Vita Pro port' DEBEMAIL='noreply@localhost' \
		dch --newversion "$candidate" --distribution UNRELEASED \
		'Enable Rockchip MPP decoding while the RDD sandbox remains active.'
fi

export DEB_BUILD_OPTIONS='nocheck noautodbgsym parallel=1'
dpkg-buildpackage -nc -B -us -uc -j1
cd /work
sha256sum ./*.deb > SHA256SUMS.packages
