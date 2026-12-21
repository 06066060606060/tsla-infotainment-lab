# Virtual USB storage

In **Diagnostics > USB storage**, choose a PC folder or a `.iso` / raw `.img`
image. The native Linux/WSL engine mounts the selected source at
`/mnt/media/usb-infotainment-lab-<uid>`. Windows paths selected by the Windows
panel are converted using the existing WSL bridge. A folder selected in the
Linux panel can also be under `/mnt/c/`.

Run **Runtime setup** once to install bindfs, fuseiso, guestmount, guestfish
and a Debian kernel for the libguestfs appliance, and to create the owned
mount directory. The kernel supports the image-reading appliance; it does
not replace the running WSL kernel. Setup needs administrator privileges;
mount and eject run as the desktop user. The dependencies are already
installed in the current development WSL environment.

- **Choose folder** mounts the folder read-write with bindfs. Changes made through
  the USB mount are saved directly in the selected folder with the desktop user's
  existing permissions. Folder mounts retain `nosuid` and `nodev`, but allow
  execution for lab scripts. Eject and reselect any folder mounted before this
  update to apply the new mount flags.
- **Choose image** mounts ISO with fuseiso, or raw IMG with a read-only
  libguestfs appliance. A single filesystem is selected automatically. If
  several are found, the panel lists their device names in the error message;
  enter one (for example `/dev/sda2`) in Partition and choose the image again.
- **Eject** unmounts without deleting the source. Stop/restart/full reset also
  eject the owned mount. Closing the panel leaves the session and mount running.
- A busy mount is not forcibly detached. Stop media playback and retry eject.

UF2 firmware payloads are not disk images. Physical USB passthrough, encrypted
images, QEMU guest sharing and writable dashcam recording are not implemented.
Sources stay outside the repository. No SquashFS file is changed.

The observed firmware calls `StorageUtils::usbMediaFolder()` in
`MediaV2::USBAccess::addNewDevices()`. Its `usb/media_path` default is
`/mnt/media`; the media labeler also reads `/proc/mounts`. The keep-awake worker
publishes `GUI_usbMediaMounted` only for an owned, actually mounted source and
records DataValue readback in `session/usb-storage-feedback.json`.
This signal is a simulation input, not proof the media indexer accepted the
files. The UI reports indexing only after observing the native media log.

## Validation (2026-12-01)

Real WSL tests mounted a temporary folder, an ISO and an ext4 raw IMG, read
`test.txt`, confirmed writes fail, and ejected each mount. Image SHA-256 values
were unchanged. Unit tests cover mount ownership, source/path validation,
partition selection, busy eject and presence reporting. The offscreen Qt test
covers request arguments, busy buttons and errors. The initial mount tests ran with the Tesla session stopped. See the later
native detection validation below; playback remains untested.


## Native detection fix (2026-12-01)

The first live attempt found the mount but failed its `get-fs-hash-m3.sh`
subprocess. The lab now ships a quoted-path equivalent on the firmware process
PATH, without changing the SquashFS or installing a global executable.
Setup creates `/mnt/lightshow` as a symlink to the owned USB mount,
refusing to overwrite an existing unrelated path. Numeric presence signals
match the firmware's `0`/`1` readback; LightShow is advertised only when its
folder exists and the dedicated alias points to this mount.

After a normal session restart and remount of `/home/xroot/usb-mount`, the
native media log confirmed one song indexed and `library loaded (art finished)`.
The firmware also scanned `/mnt/lightshow`; all four USB signals read back `1`.
Playback and running the custom show were not exercised. Refresh in the panel
now reports observed media indexing from the current mount's bounded log tail,
rather than treating a successful mount or DataValue setter as indexing proof.


## Physical storage mount repair (2026-12-02)

Physical USB transfer and filesystem mounting are separate operations. After
attaching a device to WSL, Refresh USB and select a Linux USB block device in
Physical USB device, then use Mount selected USB storage (read-only).
Only Linux-recognized USB block devices are accepted; internal disks are
rejected. The current user must have read permission on the device node.
These device permissions can reset after unplugging/replugging.

Guestmount now runs with --no-fork in the owned user service
`tsla-infotainment-usb-storage.service`. This keeps its appliance alive after
the one-shot backend exits. Eject removes its FUSE mount; closing the UI does
not terminate it. Detach refuses a physical device still mounted by the lab.

On the development host, usbipd reported a UsbDk filter conflict and Device in
error state. Device-specific forced binding resolved transfer of the selected
WDC USB SSD. Such binding changes its Windows driver association: detach alone
does not restore normal Windows use; Stop sharing (unbind) restores it.
Do not apply this automatically to every connected device.
