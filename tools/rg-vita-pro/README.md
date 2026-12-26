# RG Vita Pro release testing

Run the controller on the build computer.
Install Python 3, OpenSSH clients, FFmpeg, and Zstandard.
Use root SSH access to the Vita.
Keep the running card in TF1. Insert the disposable card into TF2.

Start a complete run:

```sh
python3 tools/rg-vita-pro/release-test.py all \
  --manifest output/RELEASE/image-validation-RC.json \
  --images-dir output/BUILD_TREE/output/images \
  --host VITA_IP --identity /PATH/TO/SSH_KEY \
  --known-hosts /PATH/TO/KNOWN_HOSTS
```

Use the audit manifest for the selected RC image.
The manifest binds the image, kernel, device tree, source commit, and media packages.
The controller requires the exact TF2 CID before erasure.
The controller refuses the root disk, eMMC, mounted cards, active swap, and devices with holders.
The controller verifies the image checksum and complete card readback.
Wi-Fi settings and the SSH public key enter only the test card.
The distributed image stays unchanged.

The default recovery backup supports one ext4 partition.
The backup includes its files and the first 16 MiB of the card.
Use `--no-backup` for an empty or disposable card without this layout.
Keep recovery archives private. Recovery archives contain credentials and private keys.

Use `flash` instead of `all` to prepare TF2 without shutdown.
Use `test --resume RUN_DIRECTORY` to start acceptance after a separate flash.
Use `all --resume RUN_DIRECTORY` to continue preparation and acceptance.
Resume keeps passed tests and never repeats a completed flash.
Failed and skipped tests run again on resume. Earlier attempts remain in the report.
Press Ctrl+C to save progress and stop.

The controller gives shutdown, card movement, cable, sign-in, and measurement prompts.
Account setup uses a private SSH terminal. The controller does not record passwords.
The controller captures kernel logs, display clocks, MST allocation, input events, sensors, power, and audio state.
Browser tests use the installed launchers and isolated profiles.
Browser reports include decoder interrupts, frame drops, frame rate, CPU use, temperature, and sandbox state.
Firefox tests verify default preferences and RDD seccomp.
Chrome tests verify renderer seccomp. Chrome GPU seccomp remains a documented limitation.
The silent YouTube reference uses the official player and records actual source dimensions.
The test blocks media outside the selected reference.
The thermal limit is 85°C. Tests stop playback at this limit.
Suspend uses the installed freeze policy. The RTC alarm provides fallback wake.
Temporary idle inhibitors stop when the controller exits or the GNOME session ends.

Open `RUN_DIRECTORY/report.md` for the readable report.
Open `RUN_DIRECTORY/report.json` for results and evidence paths.
Use `report --resume RUN_DIRECTORY` to regenerate both reports without device access.
Skipped tests keep acceptance incomplete. Failed checks prevent a passing report.
Review logs before sharing. Logs can contain network names, device addresses, and monitor serials.
Microphone capture, Fairikabe, and other RK35xx boards remain outside this first-release acceptance scope.
