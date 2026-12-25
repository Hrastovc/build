# RG Vita Pro vendor kernel

The vendor target uses the Rockchip 6.1 kernel.
The edge target retains its existing configuration.
Vendor-specific services and touch workarounds stay out of edge BSP packages.

Prepare the [browser packages](media/README.md) before building the vendor GNOME image.

Build a generic GNOME image:

```sh
mkdir -p output/vita-image-inputs
./compile.sh build USERPATCHES_PATH="$PWD/output/vita-image-inputs" \
  BOARD=anbernic-rg-vita-pro BRANCH=vendor \
  RELEASE=trixie BUILD_DESKTOP=yes DESKTOP_ENVIRONMENT=gnome DESKTOP_TIER=minimal \
  BUILD_MINIMAL=no KERNEL_CONFIGURE=no
```

Release builds use built-in DRM and USB-DP PHY drivers.
The development module deployment workflow is not part of the release image.

The first-boot setup uses landscape orientation with matching touch coordinates.
The desktop retains its normal touch mapping.
One image supports manual monitor configuration. Separate personal image builds are not required.
Keep the image inputs empty to exclude local profiles and saved layouts.

## Storage

The vendor target enables both microSD slots.
TF1 holds the system card. TF2 provides removable storage.
The tested device boots from TF1 and reads TF2 at SDR104 speed.

## Dock displays

The kernel exposes three MST streams.
Three external monitors require the internal screen off.
Two external monitors can run with the internal screen active.

Generic images leave monitor configuration to the compositor.
Open GNOME Settings → Displays to select each monitor's resolution, refresh rate, scale, and position.
Click Apply, then Keep Changes. GNOME saves accepted layouts in `~/.config/monitors.xml`.
Manual GNOME tests preserve modes, positions, rotation, scale, and the primary display.
HP G5 tests cover reconnection, connector reversal, and sign-out followed by sign-in.
Saved layouts also return after a battery boot and dock reconnection.
Select the resolution and refresh rate before enabling an additional monitor.
For HP G5 triple display, select 60.00 Hz on both P2213 monitors and disable the built-in display.
GNOME recovery repairs rejected assignments when three monitors connect through HP G5.
Recovery retains the chosen modes, positions, rotation, scale, and primary display.
Recovery matches unique monitor identities when MST connector names change.
Recovery detects recreated connectors and retries after display wake.
Recovery leaves exact saved configurations and ambiguous profiles to GNOME.
Recovery can briefly activate the internal screen. Saved layouts remain unchanged.
Recovery preserves the lock screen and waits while displays are asleep.
Keep `DISABLE=1` to let GNOME restore layouts without the optional dock helper.
User settings in `~/.config/vita-dock-displays.conf` override system settings.

The kernel preserves the Dell P2213's original modes and adds 1680x1050 at 60.004 Hz.
GNOME labels the added mode 60.00 Hz. Its pixel clock is 125 MHz.
The original 146.25 MHz timing remains available as 59.95 Hz.
The model-specific quirk requires no captured EDID, monitor serial, or profile service.
The quirk covers P2213 DVI and DisplayPort inputs.
Other monitors retain their reported modes.

Refresh choices depend on monitor capabilities. Arbitrary refresh values are not available through GNOME Settings.
The P2213 advertises 56–75 Hz. P2720D advertises 49–75 Hz.
A 30 Hz progressive mode lies outside these ranges.
Reduce resolution when the available refresh modes cannot fit the link budget.

## Optional dock automation

Optional automation requires GNOME Wayland, `gdctl`, and `python3-gi`.
The GNOME image includes these dependencies.
Other desktops keep their normal display configuration.

Enable automatic preferred modes in `/etc/vita-dock-displays.conf`:

```sh
DISABLE=0
MODE=auto
```

The helper verifies logical monitor assignments before changing displays.
GNOME's verification API does not test the kernel's bandwidth allocation.
The kernel rejects layouts above the link budget.
A 65-slot request leaves the tested 59-slot hardware state active.
GNOME can report temporary success before the kernel rejects the commit.
Use tested timings within the negotiated link budget.
Read logs from `$XDG_RUNTIME_DIR/vita-dock-displays.log`.

## HP G5 triple preset

The previous hardware tests use these cables:

- P2720D: DisplayPort to DisplayPort.
- First P2213: HDMI to DVI.
- Second P2213: DisplayPort to DVI.

The release target now connects both P2213 monitors through dock DisplayPort and P2720D through dock HDMI.
Native modes, reconnection, and login pass with this wiring.

| Monitor | Native resolution | Refresh | Pixel clock | MST slots |
|---------|-------------------|---------|-------------|-----------|
| P2720D | 2560×1440 | 59.951 Hz | 241.5 MHz | 29 |
| Each P2213 | 1680×1050 | 59.949 Hz | 125 MHz | 15 |

Two HBR3 lanes provide 63 slots without DSC.
The preset uses 59 slots at RGB, 8 bits per channel.
Both P2213 monitors require custom blanking.
Their original 146.25 MHz timings exceed the link capacity with all three displays active.
Manual GNOME configuration can select the kernel's 60.00 Hz mode instead of installing this older preset.
Both P2213 streams then use 125 MHz and retain the same 15-slot allocation.

List connected monitors:

```sh
gdctl show --modes
```

Replace `card0-DP-X` with the first P2213 connector.
Create the profile from that monitor's EDID:

```sh
sudo vita-dock-profile /sys/class/drm/card0-DP-X/edid \
  /etc/vita-dock-edid/P2213-A.force.bin --p2213-125mhz
```

Repeat for the second P2213. Use `P2213-B.force.bin` as its output filename.
The tool preserves each monitor's identity and rejects unsupported models or invalid EDIDs.
The service matches the exact monitor identity before applying a profile.
Captured EDIDs contain monitor serials. Keep these files private.

Install the preset and restart the profile service:

```sh
sudo install -m644 /usr/share/doc/vita-dock/hp-g5-triple.conf /etc/vita-dock-displays.conf
sudo systemctl restart vita-dock-edid.service
```

Reconnect the dock after changing the configuration.
The internal screen returns when the dock disconnects.
Both HP G5 connector orientations and repeated reconnection pass.
Switching from direct HDMI to HP G5 preserves all three native modes.

For configured image builds, save profiles under `$USERPATCHES_PATH/vita-dock-edid/`.
Save the preset as `$USERPATCHES_PATH/vita-dock-displays.conf`.
The board hook copies these optional inputs into the image.
Generic builds contain no captured EDIDs or personal monitor settings.

Remove the profiles and reconnect the dock to undo EDID overrides.
Set `DISABLE=1` to return layout control to the compositor.

## Other display results

HP G5 passes two native external modes with the internal screen active.
Direct USB-C DP passes P2720D at 2560x1440 in both orientations over four HBR2 lanes.
Direct HDMI passes P2213 at 1680x1050 through HDMI-to-DVI.
The first HDMI connection can miss EDID and use a 1080p fallback. Reconnection restores native P2213 detection.
The tested USB-C-to-HDMI cable with HDMI-to-DVI and DVI cabling produces no picture on P2213.

Fairikabe remains outside the first release's validated hardware scope.
The following Fairikabe results remain experimental.

Fairikabe passes two native modes over four HBR3 lanes in reverse orientation.
Fairikabe can omit P2720D's native timing when another DVI sink connects.
The kernel exposes P2720D's 2560x1440 mode on MST connectors without an EDID profile.
The kernel preserves the hub's preferred mode.

GNOME can retain a video port that cannot drive 1440p.
Release the old assignments before selecting native modes:

1. Disable both external displays. Apply the internal layout.
2. Enable P2720D at 2560x1440, 59.95 Hz. Disable the built-in display and apply.
3. Enable P2213 at 1680x1050, 60.00 Hz. Apply and keep the layout.

Save the preferred arrangement in GNOME Display Settings.

For other missing timings, capture a verified EDID through a direct connection before creating a restoration profile.
Use `vita-dock-profile INPUT OUTPUT.bin` to save that verified EDID.
Ordinary `.bin` profiles apply only when the preferred resolution is absent.
Custom `.force.bin` profiles also replace matching EDIDs that contain the same resolution.

Fairikabe's normal orientation times out on the first AUX read before link training.
The second Fairikabe DP-to-HDMI MST hub remains unsupported in the tested cascade.
DSI shutdown can log command timeouts. The tested dock removal restores the internal screen.

## Browser video decoding

The vendor GNOME image includes Firefox ESR and Google Chrome with MPP-backed VA-API decoding.
The board enables the MPP service, video decoder, and decoder IOMMU.
Video group members can access the decoder and system DMA heaps.
H.264 and VP9 hardware decoding each match 120 software reference frames.
H.264 and VP9 tests cover 1080p60 in both browsers.
Firefox retains its RDD sandbox.
Chrome retains renderer seccomp but skips GPU seccomp on the tested vendor stack.
This Chrome limitation remains documented for the first release.
The launchers contain no sandbox-disable flags.

The package supplies private decoder libraries and default Firefox preferences.
The package restores the stock browser launchers when removed.
Browser updates remain enabled. New browser versions require repeat hardware validation.
The package contains no monitor profile.

The silent YouTube reference exercises a 3840×2160 source at 60 frames per second in Chrome.
The test uses the official player on a 2560×1440 monitor.
The frame-counter reference does not establish performance for complex 4K content.
GPU acceleration alone does not establish hardware video decoding.
Check decoder activity, frame drops, temperature, and playback quality when testing other codecs.

## Board validation

The port includes panel, touch, controls, audio, charger, and battery support.
The amplifier driver remains a separate AW87391 backport.
The vendor kernel supplies the charger and battery gauge drivers.
The patch series retains charger startup and resource fixes without duplicate driver definitions.
The charger starts charging when power connects after a battery-only boot.
The hardware test uses the existing 500 mA input limit.
The gauge reads nominal capacity from the board's battery data.
P2P addresses derive from each device's machine ID rather than a shared fixed address.

Hardware tests cover RG Vita Pro with GNOME Wayland and the vendor 6.1.172 kernel.

| Function | Validated result |
|----------|------------------|
| Boot and storage | Fresh generic image; TF1 boot; TF2 SDR104 read. |
| Display and touch | First-boot setup, desktop orientation, touch, and dock removal. |
| Controls | 17 gamepad keys, Home, stick clicks, four stick axes, and GPIO rumble. |
| Motion | ICM42607P acceleration, angular velocity, temperature, and GNOME rotation. |
| Audio | Internal speakers, wired headphone stereo, and MD 44067 A2DP/SBC stereo at 48 kHz. |
| Network | Wi-Fi, SSH, and Bluetooth pairing. |
| Power | Nominal 5 Ah reporting, charging after battery boot, shutdown, and reboot. |
| Suspend | Repeated s2idle cycles; Power wake; working touch and Wi-Fi. |

The vendor target enables s2idle for GNOME Suspend.
Power wakes the device with working touch and Wi-Fi.
Firmware deep sleep remains unsupported.
Microphone capture remains deferred from the first release.
Rumble uses a separate `gpio-vibrator` input device with `FF_RUMBLE` support.
Motion uses the `icm42607p-accel` and `icm42607p-gyro` IIO devices.
The IMU supports direct readings. Buffered capture remains unavailable.
Applications need support for these Linux interfaces.
Power wake preserves rumble, GNOME rotation, touch, and Wi-Fi with both drivers loaded.
Analog Z/RZ events remain unverified.
Other RK35xx boards have no hardware regression results.
