# Linux on the ORICO TS200 NAS

This branch builds an Armbian image for the ORICO TS200 (board M7X7-77199D).
Armbian runs from a USB stick. The stock bootloader stays on the NAS.
You change one saved bootloader setting. You can change it back.

This is a private port. Armbian does not support it. You can lose data. Use it at your own risk.

## Status

| Part | State |
|---|---|
| Start from USB with the stock U-Boot | Works |
| Serial console, Ethernet, both SATA ports, eMMC | Works |
| Image from this branch | **Not tested on the NAS yet** |
| Restart after a power loss, long SATA writes | Not tested yet |
| HDMI, video, audio | Not supported |

The kernel is the vendor version 6.6.54. It does not have the newer 6.6 security fixes. Do not open the NAS to the internet.

## Do not do this

- **Do not write to `mmcblk0boot0` or `mmcblk0boot1`.** They hold the bootloader. A wrong bootloader bricks the NAS.
- **Do not use an XpressReal T3 image or bootloader.** The T3 has the same chip but different RAM.
- **Do not install Linux to the eMMC.** Nothing here needs it.

The build does not make a bootloader. It stops if the image contains one.

## You need

- A USB stick with 4 GB or more.
- A 3.3 V USB serial adapter for the setup. After the setup, you do not need it.
- Three jumper wires.
- A Linux computer with about 50 GB of free space and `sudo` or Docker.

## Serial connector

The serial port is the white 4-pin connector near the `TS200` text on the board. The pin names are on the board.

![Serial connector on the TS200 board](ORICO-TS200-serial.jpg)

| Pin on the board | Connect to the adapter |
|---|---|
| `3.3V` | **Nothing** |
| `TX` | `RX` |
| `RX` | `TX` |
| `GND` | `GND` |

**Do not use the connector above it.** It looks the same, but it is a USB port with 5 V. Its pins are `GND`, `D1+`, `D1-` and `5V`.

Turn the NAS off before you connect the wires. Set the adapter to 3.3 V, not 5 V.

Settings: 460800 baud, 8N1. If you see no text, exchange the `TX` and `RX` wires.

## 1. Build the image

```sh
git clone --depth=1 -b orico-ts200 https://github.com/Hrastovc/build armbian-ts200
cd armbian-ts200
./compile.sh build BOARD=orico-ts200 BRANCH=vendor RELEASE=trixie \
    BUILD_MINIMAL=yes BUILD_DESKTOP=no KERNEL_CONFIGURE=no
```

The image is in `output/images/`.

## 2. Write the USB stick

**This erases the stick.** Find its name with `lsblk`. Replace `sdX` with this name.

```sh
sudo dd if=output/images/NAME.img of=/dev/sdX bs=4M conv=fsync status=progress
```

## 3. Start Armbian one time

This step saves nothing.

1. Turn the NAS off. Connect the [serial adapter](#serial-connector). Open a terminal, for example `picocom -b 460800 /dev/ttyUSB0`.
2. Put the stick into the NAS. Turn the NAS on.
3. Press **Esc** when you see `Hit Esc or Tab`. Do not press Tab. You get the prompt `Realtek>`.
4. Run these commands:

```
usb start
fatload usb 0:1 0x1200000 image
fatload usb 0:1 0x3000000 rtd1619b-orico-ts200.dtb
fatload usb 0:1 0x3100000 uinitrd
booti 0x1200000 0x3100000 0x3000000
```

Log in as `root` with the password `1234`. Armbian asks for a new password.

## 4. Always start from USB

Do this only after step 3 works. Get the `Realtek>` prompt again.

First, write down the current setting:

```
printenv bootcmd
```

Then save the new setting. The first command is one line:

```
setenv bootcmd 'usb start; if fatload usb 0:1 0x1200000 image; then if fatload usb 0:1 0x3000000 rtd1619b-orico-ts200.dtb; then if fatload usb 0:1 0x3100000 uinitrd; then booti 0x1200000 0x3100000 0x3000000; fi; fi; fi; bootr'
printenv bootcmd
saveenv
```

Run `saveenv` only if `printenv` shows the full line.

`bootr` starts the ORICO firmware if there is no stick. To start only Linux, replace `bootr` with `reset`. The NAS then tries again until it finds the stick.

To go back to the original setting:

```
setenv bootcmd bootr
saveenv
```

## Updates

`apt upgrade` is safe for Debian packages. The image blocks the kernel packages from apt.armbian.com. They are for the T3, and the TS200 does not start with them.

To update the kernel, build a new image from this branch. Copy the packages `linux-image-vendor-realtek-rtd1619b*.deb` and `linux-dtb-vendor-realtek-rtd1619b*.deb` from `output/debs/` to the NAS. Then run:

```sh
sudo apt install ./linux-image-*.deb ./linux-dtb-*.deb
```

Keep a second stick that works. The stock U-Boot does not go back to an old kernel.

## If the NAS does not start

1. Put the stick into a computer. The first partition must have `Image`, `uInitrd` and `rtd1619b-orico-ts200.dtb` at the top level.
2. Write the stick again, or use your second stick.
3. Connect the serial adapter and do step 3.

## How it works

The stock U-Boot reads three files from the first FAT partition. It does not read `boot.scr` or `armbianEnv.txt`.

| File | Load address | Notes |
|---|---|---|
| `Image` | `0x01200000` | The original address `0x01008000` is in firmware RAM. |
| `rtd1619b-orico-ts200.dtb` | `0x03000000` | Contains the kernel command line. |
| `uInitrd` | `0x03100000` | Must stay below 4 MB. U-Boot moves it to just below `0x14000000`. |

The firmware owns parts of the RAM. Linux writes to these ranges are lost, and the RAM reads back as zero:

| Range | Size |
|---|---|
| `0x00c40000` to `0x01000000` | 3.75 MB |
| `0x0fe00000` to `0x10000000` | 2 MB |
| `0x11000000` to `0x13c00000` | 44 MB |

The device tree reserves these ranges. Without this, random programs crash and files in memory become corrupt.

## Files in this branch

| Path | Purpose |
|---|---|
| `config/boards/orico-ts200.csc` | Board settings and image checks |
| `patch/kernel/archive/realtek-rtd1619b-6.6/dt/` | Device tree |
| `patch/kernel/archive/realtek-rtd1619b-6.6/0001-*.patch` | Keeps the drive bays powered |
| `packages/bsp/orico-ts200/99-uboot` | Makes the small ramdisk |
| `packages/bsp/orico-ts200/sync-dtb` | Copies the device tree to the place where U-Boot reads it |
| `packages/bsp/orico-ts200/apt-preferences` | Blocks the T3 kernel packages |
