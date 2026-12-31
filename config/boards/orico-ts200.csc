# Realtek RTD1619B quad core 2GB RAM 8GB eMMC 2x SATA 1x GBE USB NAS
declare -g BOARD_NAME="TS200"
declare -g BOARD_VENDOR="orico"
declare -g BOARDFAMILY="realtek-rtd1619b"
declare -g BOARD_MAINTAINER="Hrastovc"
declare -g INTRODUCED="2023"
declare -g KERNEL_TARGET="vendor"
declare -g KERNEL_TEST_TARGET="vendor"
declare -g DEFAULT_CONSOLE="serial"
declare -g DESKTOP_SUPPORT="no"
declare -g BOOT_FDT_FILE="realtek/rtd1619b-orico-ts200.dtb"

# Armbian runs from USB. Do not offer to copy the system to the eMMC.
declare -g INSTALL_CLONE_SUPPORTED="no"

# The ramdisk mounts LABEL=ROOT. Stock U-Boot reads the FAT partition.
# Only this size is tested. A larger partition can get a different FAT type.
declare -g ROOTFS_TYPE="ext4"
declare -g ROOT_FS_LABEL="ROOT"
declare -g BOOTFS_TYPE="fat"
declare -g BOOT_FS_LABEL="BOOT"
declare -g BOOTSIZE=256

# /etc/initramfs/post-update.d/99-uboot needs both.
declare -g EXTRA_BSPDEPS="busybox-static, cpio"

# The family file sets the bootloader and the console of the XpressReal T3.
# Set these values here, because the family file overwrites the board file.
function post_family_config__orico_ts200_stock_uboot() {
	declare -g SERIALCON="ttyS0:460800"

	# The stock U-Boot stays in eMMC boot0 and boot1.
	# A T3 bootloader bricks the board. Do not build or write one.
	declare -g BOOTCONFIG="none"
	unset UBOOT_TARGET_MAP
	unset -f write_uboot_platform

	# Stock U-Boot does not read boot.scr or armbianEnv.txt.
	# The kernel command line is in the device tree.
	declare -g BOOTSCRIPT=""
	declare -g BOOTENV_FILE=""
}

function custom_kernel_config__orico_ts200_nas() {
	opts_y+=("NFSD_V4")
	opts_m+=("WIREGUARD")
}

function post_family_tweaks_bsp__orico_ts200() {
	local src="${SRC}/packages/bsp/orico-ts200"

	# Replaces the common 99-uboot. Its ramdisk is too large for stock U-Boot.
	install -Dm755 "${src}/99-uboot" "${destination}/etc/initramfs/post-update.d/99-uboot"
	install -Dm755 "${src}/ramdisk-init" "${destination}/usr/lib/ts200/ramdisk-init"
	install -Dm755 "${src}/sync-dtb" "${destination}/usr/lib/ts200/sync-dtb"
	install -Dm644 "${src}/dpkg.cfg" "${destination}/etc/dpkg/dpkg.cfg.d/ts200"
	install -Dm644 "${src}/apt-preferences" "${destination}/etc/apt/preferences.d/ts200"
}

# Stop the build if the image has a bootloader, or if a boot file is missing.
function pre_umount_final_image__orico_ts200_check_boot() {
	local boot="${MOUNT}/boot" file

	[[ "${BOOTCONFIG}" == "none" ]] || exit_with_error "The TS200 must keep the stock U-Boot" "BOOTCONFIG=${BOOTCONFIG}"
	[[ ! -e "${MOUNT}/usr/lib/u-boot/platform_install.sh" ]] || exit_with_error "The image can write a bootloader" "platform_install.sh"

	run_host_command_logged "${SRC}/packages/bsp/orico-ts200/sync-dtb" "${boot}"

	for file in Image uInitrd rtd1619b-orico-ts200.dtb; do
		[[ -s "${boot}/${file}" ]] || exit_with_error "Boot file missing" "${file}"
	done
	[[ $(stat -c %s "${boot}/uInitrd") -lt 4000000 ]] || exit_with_error "Ramdisk too large for stock U-Boot" "uInitrd"
}
