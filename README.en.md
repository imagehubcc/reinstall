# reinstall: configurable partitions

Fork of [bin456789/reinstall](https://github.com/bin456789/reinstall) with configurable GPT partitions for Linux-to-Ubuntu 24.04 x86_64 cloud-image installation.

**Reinstallation erases the entire target disk, including any existing `/data` partition. Back up data first.**

## Usage

Clone the complete repository:

```sh
git clone --branch main https://github.com/imagehubcc/reinstall.git
cd reinstall
sudo bash reinstall.sh ubuntu 24.04 \
  --username root --password 'YOUR_ROOT_PASSWORD' \
  --ssh-port 2222 \
  --root-size 64GiB --boot-size 2GiB --data-size rest --hold 2
```

`--username root` selects the root account; `--password` sets the selected account's password. Replace `YOUR_ROOT_PASSWORD` with your own password. Omit these options to configure login interactively.

- Use single quotes around passwords to protect characters such as `$`, `!`, and spaces from shell interpretation; the quotes are not part of the password. If the password contains a single quote, omit `--password` and enter it at the prompt instead. Interactive entry also avoids storing the password in shell history.
- On Ubuntu, `--username alice` creates a regular account with home directory `/home/alice` and uses the supplied password for that account. It grants passwordless sudo, including `sudo -i` for a root shell; it does not also set root's password or explicitly enable root SSH password login.

`--ssh-port 2222` sets the new system’s SSH port to 2222. Replace it with your preferred port and allow access in your firewall or security group. Omit this option to use port 22. After installation, connect with `ssh -p 2222 root@SERVER_IP`.

Use `--hostname web01` to set the hostname and `--dns 1.1.1.1,9.9.9.9` to configure DNS during and after installation. Use `--mirror mirror.nju.edu.cn` to select a mirror regardless of location. Cloud-image installs do not support the USTC mirror.

Normally, reboot after preparation to start installation. On Linux, you can select `--kexec`. LiveOS selects it automatically. In kexec mode, run `sudo kexec -e` when prompted. Check the target disk carefully in LiveOS.

With `--hold 2`, the installer pauses after completion with the new system mounted at `/os`; inspect it and reboot into Ubuntu. Omit this option for an automatic final reboot.

BIOS/UEFI is detected automatically. UEFI defaults to a 512MiB EFI partition; BIOS uses a 1MiB BIOS-GRUB partition. `--efi-size` is an optional UEFI-only override and is rejected on BIOS before disk partitioning.

## Multiple disks

For Linux to Ubuntu 24.04 x86_64 cloud installs, use the complete checkout even with the default layout. Check the disk inventory first. Replace the sample name before running.

```sh
sudo bash reinstall.sh ubuntu 24.04 --target-disk /dev/sdb --boot-size 2GiB --dry-run
```

The preview checks disk selection and layout without downloads, boot changes or disk writes. It estimates a 2 GiB temporary installer. Remove `--dry-run` to prepare installation. Select a whole device or a `/dev/disk/by-id/` link. The default is the unique disk backing root. On multi-disk hosts type the device name to confirm. For automation, `--target-disk /dev/sdb --confirm-disk sdb` skips only that prompt.

The installer rechecks disk count, PTUUID, size and available hardware identifiers. It refuses ambiguous or changed targets, partitions and detected RAID, LVM, ZFS, Btrfs or LUKS members. Blank disks require unique hardware identity. Use the dedicated two-disk mode below for Linux MD. Only the target is repartitioned. Boot preparation can modify the original system and EFI boot entries. Keep console access and check firmware priority, particularly with BIOS. Other installation paths do not have these checks.

## Partition options

| Option | Purpose |
| --- | --- |
| `--root-size SIZE` or `--root-size rest` | Optional; fixed size minimum 8GiB; omission rules below |
| `--boot-size SIZE` | Optional separate `/boot`; minimum 512MiB; omit or use `0` to keep it in root |
| `--data-size SIZE /PATH` or `--data-size rest /PATH` | Repeat for multiple data partitions; fixed minimum 1GiB; at most one `rest` |
| `--data-size SIZE` or `--data-size rest` | Legacy single-data-partition syntax; `0` disables it |
| `--data-mount /PATH` | Data mount point; default `/data` |
| `--efi-size SIZE` | Optional UEFI size override; default 512MiB, minimum 100MiB |

For a separate 2GiB boot partition with all remaining space assigned to root:

```sh
sudo bash reinstall.sh ubuntu 24.04 --target-disk /dev/nvme0n1 --boot-size 2GiB
```

An explicit `--root-size rest` is also supported. Login options can be added as needed.

`/data` is only the default mount point. `/home`, `/opt`, and other allowed paths use the same mechanism. Multiple custom data partitions are supported on the same target disk:

```sh
sudo bash reinstall.sh ubuntu 24.04 \
  --root-size 64GiB --boot-size 2GiB \
  --data-size 50GiB /home \
  --data-size 30GiB /opt \
  --data-size rest /data
```

The legacy `--data-size rest --data-mount /home` syntax and default `/data` mount point remain supported. Do not mix paired and legacy data syntax. Critical system paths such as `/etc`, `/usr`, and `/var`, and paths containing symlinks, are rejected. The target disk is still erased; existing data is not preserved.

Omitted options use these defaults:

- Boot/EFI-only or explicit root `rest`: remaining space goes to root, with no data partition.
- All data sizes fixed, with root omitted or `--root-size rest`: root receives the space remaining after all data partitions.
- Data `rest` requires an explicit fixed `--root-size SIZE`; omission produces a message asking you to supply it, rather than choosing a size for you.
- A data mount point without a data size implies data `rest` and likewise requires an explicit fixed root size.
- Root `rest` without data partitions is valid. At most one explicit `rest` is allowed across root and data. A data `rest` partition is placed after all fixed data partitions, regardless of argument order.
- Duplicate or nested mount points, multiple `rest` requests, mixed paired/legacy syntax, and data `0` plus a mount point are rejected. Missing required values, invalid values, and insufficient capacity are also rejected.

Sizes accept positive integers in MiB/GiB/TiB, MB/GB/TB, or binary aliases M/G/T. When root and all data partitions have fixed sizes, extra space stays unallocated.

**Custom partitions currently support only Linux-to-Ubuntu 24.04 x86_64 cloud-image installation.** Without custom partition options, the original upstream script’s default installation behavior and features apply.

Custom layouts do not support other OS versions, ARM, Windows entry points, ISO installation, LVM, hardware RAID reconfiguration, encryption, or preserving existing partitions.

See the [Chinese README](README.md), [partition and maintenance guide](CUSTOM-PARTITIONS.md), [validation scope](VPS-VALIDATION.md), and [upstream documentation](https://github.com/bin456789/reinstall#readme).

## Upstream updates

Maintainers merge upstream changes on a candidate branch and update `main` after regression checks and full BIOS and UEFI reinstall and boot tests pass.

## Two-disk Linux software RAID

Linux to Ubuntu 24.04 x86_64 cloud images only. Install `mdadm` on the source OS. Allow at least 4 GiB RAM for staging. **Both selected disks are erased without confirmation.** Preview the layout first.

```sh
sudo bash reinstall.sh ubuntu 24.04 --raid 0 --raid-disks /dev/sda,/dev/sdb \
  --rebuild-raid --ssh-key ~/.ssh/id_ed25519.pub --root-size 100GiB --data-size rest /data --dry-run
```

Remove `--dry-run` and supply a key or password to prepare installation. Reboot after successful preparation. Choose `--raid 0` or `--raid 1`. Existing healthy arrays require `--rebuild-raid`. Use `--raid same --rebuild-raid` to infer both disks and the level from a direct MD root. To remove an array, use `--raid none --raid-disks /dev/sda,/dev/sdb --target-disk /dev/sda --rebuild-raid`. This also clears the other disk.

Sizes are logical capacities. Each MD layout mirrors `/boot` (default 2 GiB), installs GRUB on both BIOS disks or uses separate UEFI ESPs, and applies the chosen level to root and data. A RAID0 root requires both disks. No data migration, degraded source, nested arrays or LVM.
