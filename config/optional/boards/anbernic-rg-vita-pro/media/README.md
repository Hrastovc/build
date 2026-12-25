Build the runtime package on ARM64 Debian 13.
Install `build-essential cmake pkg-config libva-dev libdrm-dev binutils dpkg-dev python3 git`.

Run `python3 prepare-sources.py SOURCES` to fetch the pinned source archives.
Run `python3 build-runtime.py --archives SOURCES --work EMPTY_DIRECTORY --output PACKAGES`.
The build requires an empty work directory.
Use `--assemble-only` with the existing work directory to retry package assembly.
Keep the source archives with the release packages.

Run `bash build-firefox.sh FIREFOX_WORK_DIRECTORY` to rebuild Firefox in Docker.
The Firefox build uses one job, 16 GiB RAM, and up to 16 GiB swap.
Provide 70 GiB free space and at least 16 GiB active host swap.
The build checks Debian signatures, source hashes, and the patched policy files.
Keep the Firefox source archives and generated packages with the release artifacts.

Run `python3 image-packages.py PACKAGES --collect RUNTIME.deb FIREFOX.deb CHROME.deb` to prepare the image packages.
Run `python3 image-packages.py PACKAGES` to verify the image packages.
Set `VITA_MEDIA_PACKAGES_DIR=PACKAGES` for the image build. The default is `output/vita-media`.
Vendor GNOME images for Debian 13 enable the media extension automatically.

The package installs private MPP and VA-API libraries. RGA remains disabled.
The launchers select these libraries for Firefox and Chrome.
Firefox requires the accompanying RDD policy patch and rebuilt ESR package.
The Firefox media sandbox stays enabled.

Chrome hardware decoding retains renderer seccomp. Chrome skips GPU seccomp on this tested vendor stack.
The first release documents this limitation. No launcher disables browser sandbox checks.

GNOME retains monitor modes and arrangements. This package contains no monitor profile.
