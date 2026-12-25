# @description Install the tested RG Vita Pro browser media packages.

function rg_vita_media_target() {
	[[ "${BOARD}" == anbernic-rg-vita-pro && "${BRANCH}" == vendor && "${RELEASE}" == trixie &&
		"${BUILD_DESKTOP}" == yes && "${DESKTOP_ENVIRONMENT}" == gnome ]]
}

function post_install_kernel_debs__rg_vita_media() {
	rg_vita_media_target || return 0
	local recipe="${SRC}/config/optional/boards/anbernic-rg-vita-pro/media"
	local packages="${VITA_MEDIA_PACKAGES_DIR:-${SRC}/output/vita-media}"
	local manifest="${packages}/packages.json"
	[[ -f "$manifest" ]] || exit_with_error "Prepare the Vita media packages before building the image" "$packages"
	local -a files=()
	local listing
	listing=$(python3 "$recipe/image-packages.py" "$packages" --list) ||
		exit_with_error "Vita media package verification fails" "$packages"
	mapfile -t files <<< "$listing"
	[[ ${#files[@]} == 3 ]] || exit_with_error "The Vita image needs three media packages"
	mkdir -p "${SDCARD}/tmp/vita-media"
	local file package_args=""
	for file in "${files[@]}"; do
		[[ "$file" =~ ^[a-zA-Z0-9.+~_-]+\.deb$ ]] || exit_with_error "Invalid media package filename"
		install -m644 "${packages}/$file" "${SDCARD}/tmp/vita-media/$file"
		package_args+=" /tmp/vita-media/$file"
	done
	use_clean_environment=yes chroot_sdcard_apt_get_install "$package_args"
	rm -rf "${SDCARD:?}/tmp/vita-media"
}
