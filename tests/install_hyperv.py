#!/usr/bin/env python3
"""Reinstall in fresh local Hyper-V guests using a verified Ubuntu cloud VHDX."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import io
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
import uuid

import paramiko
import pycdlib
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from install_boot import LAYOUTS, VM


def powershell(script, **values):
    env = dict(os.environ, **{'REINSTALL_HV_' + k: str(v) for k, v in values.items()})
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
         '$ErrorActionPreference="Stop"; $ProgressPreference="SilentlyContinue"; '
         '[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); ' + script],
        env=env, encoding='utf-8', errors='replace', capture_output=True, timeout=300)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip())
    return result.stdout.strip()


CREATE_VM = r"""
$name=$env:REINSTALL_HV_NAME
$disk=$env:REINSTALL_HV_DISK
if (Get-VM -Name $name -ErrorAction SilentlyContinue) { throw "VM already exists: $name" }
$network=Get-VMSwitch -Name $env:REINSTALL_HV_SWITCH
$cross=$env:REINSTALL_HV_CROSS -eq 'True'
if ($cross) { Resize-VHD -Path $disk -SizeBytes 40GB }
else { Resize-VHD -Path $disk -SizeBytes 32GB }
$generation=[int]$env:REINSTALL_HV_GENERATION
$vm=New-VM -Name $name -Generation $generation -MemoryStartupBytes 4GB -VHDPath $disk `
    -Path $env:REINSTALL_HV_WORK -SwitchName $network.Name
# A host default that enables ballooning can starve update-initramfs.
Set-VMMemory -VM $vm -DynamicMemoryEnabled $false -StartupBytes 4GB
Set-VM -VM $vm -ProcessorCount 4 -AutomaticCheckpointsEnabled $false `
    -AutomaticStartAction Nothing -AutomaticStopAction ShutDown
if ($generation -eq 2) {
    Set-VMFirmware -VM $vm -EnableSecureBoot Off -FirstBootDevice (Get-VMHardDiskDrive -VM $vm)
}
$dvd=Get-VMDvdDrive -VM $vm
if ($dvd) { Set-VMDvdDrive -VMDvdDrive $dvd -Path $env:REINSTALL_HV_SEED }
else { Add-VMDvdDrive -VM $vm -Path $env:REINSTALL_HV_SEED | Out-Null }
if ($cross) {
    $target=Join-Path $env:REINSTALL_HV_WORK 'target.vhdx'
    $data=Join-Path $env:REINSTALL_HV_WORK 'data.vhdx'
    New-VHD -Path $target -SizeBytes 32GB -Dynamic | Out-Null
    New-VHD -Path $data -SizeBytes 512MB -Dynamic | Out-Null
    if ($generation -eq 1) {
        Add-VMHardDiskDrive -VM $vm -ControllerType IDE -ControllerNumber 0 -ControllerLocation 1 -Path $target
        if (!(Get-VMScsiController -VM $vm)) { Add-VMScsiController -VM $vm | Out-Null }
    } else {
        Add-VMHardDiskDrive -VM $vm -ControllerType SCSI -Path $target
    }
    Add-VMHardDiskDrive -VM $vm -ControllerType SCSI -Path $data
    if ($env:REINSTALL_HV_RAID) {
        $other=Join-Path $env:REINSTALL_HV_WORK 'other.vhdx'
        New-VHD -Path $other -SizeBytes 768MB -Dynamic | Out-Null
        Add-VMHardDiskDrive -VM $vm -ControllerType SCSI -Path $other
    }
}
Start-VM -VM $vm | Out-Null
[string]$vm.Id
"""

ADDRESS = r"""
$adapter=Get-VMNetworkAdapter -VMName $env:REINSTALL_HV_NAME
if (!$adapter.MacAddress) { return }
$ipv4=@($adapter.IPAddresses | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' -and $_ -notlike '169.254.*' })
$ipv4+=@(Get-NetNeighbor -InterfaceAlias 'vEthernet (Default Switch)' -AddressFamily IPv4 |
    Where-Object { ($_.LinkLayerAddress -replace '[-:]','') -eq $adapter.MacAddress } |
    Select-Object -ExpandProperty IPAddress)
$ipv4 | Select-Object -Unique
"""


class HyperV(VM):
    target_disk = '/dev/sda'
    install_port = 2222

    def __init__(self, firmware, source, work, layout, base_disk, revision, force_cn):
        super().__init__(firmware, source, work, layout)
        self.force_cn = force_cn
        self.entry_options = "--force-cn" if force_cn else ""
        if force_cn:
            self.network_probe = (
                'curl -4 -fsSL --retry 2 --max-time 30 '
                'http://mirror.nju.edu.cn/ubuntu/dists/noble-security/InRelease >/dev/null')
        self.base_disk = base_disk
        self.revision = revision
        self.name = f'reinstall-{work.parent.name}-{firmware}'
        self.hostname = self.name
        self.prepare_guard = (
            'test "$(systemd-detect-virt)" = microsoft\n'
            f'test "$(hostname)" = {self.hostname}\n'
            'test "$(lsblk -e 2 -dn -o TYPE | grep -cx disk)" = {count}')
        self.port = 22
        self.vm_id = None
        self.addresses = []
        self.last_lookup = 0
        self.cross = False
        self.network = None

    def setup(self):
        private = Ed25519PrivateKey.generate()
        self.key.write_bytes(private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()))
        self.auth_key = paramiko.Ed25519Key.from_private_key_file(str(self.key))
        public = private.public_key().public_bytes(serialization.Encoding.OpenSSH,
                                                    serialization.PublicFormat.OpenSSH)
        self.key.with_suffix('.pub').write_bytes(public + b'\n')
        seed = {'hostname': self.hostname, 'disable_root': False, 'ssh_pwauth': False,
                'users': [{'name': 'root', 'lock_passwd': False,
                           'ssh_authorized_keys': [public.decode()]}]}
        files = {'user-data': '#cloud-config\n' + json.dumps(seed) + '\n',
                 'meta-data': 'instance-id: ' + secrets.token_hex(16) + '\n'}
        if self.network:
            files['network-config'] = json.dumps({
                'version': 2, 'ethernets': {'eth0': {
                    'addresses': [str(self.address) + '/24'],
                    'routes': [{'to': 'default', 'via': str(self.network[1])}],
                    'nameservers': {'addresses': [str(server) for server in self.dns]},
                }}
            })
        iso = pycdlib.PyCdlib()
        iso.new(interchange_level=3, joliet=3, rock_ridge='1.09', vol_ident='CIDATA')
        for name, config in files.items():
            contents = config.encode()
            iso.add_fp(io.BytesIO(contents), len(contents),
                       iso_path='/' + name.upper().replace('-', '_') + ';1',
                       rr_name=name, joliet_path='/' + name)
        iso.write(str(self.work / 'seed.iso'))
        iso.close()
        subprocess.run(['git', 'archive', '--format=tar.gz', '-o',
                        str(self.work / 'source.tar.gz'), self.revision], cwd=self.source, check=True)

    def start(self, seed=True):
        disk = self.work / 'disk.vhdx'
        # Copy using an exclusive destination, so an existing image is never overwritten.
        with self.base_disk.open('rb') as src, disk.open('xb') as dst:
            shutil.copyfileobj(src, dst, length=4 * 1024 * 1024)
        self.vm_id = str(uuid.UUID(powershell(
            CREATE_VM, NAME=self.name, DISK=disk, WORK=self.work, SEED=self.work / 'seed.iso',
            CROSS=self.cross, RAID=self.raid or "", SWITCH=self.switch, GENERATION=1 if self.firmware == 'bios' else 2)))
        self.note(f'{self.firmware}: started {self.name}')

    def is_running(self):
        # During guest-managed reboots Hyper-V keeps the VM registered.
        return self.vm_id is not None

    def use_installer_port(self):
        self.port = self.install_port

    def ssh(self, command, data=None, timeout=60, check=True):
        now = time.monotonic()
        if self.network:
            self.addresses = [str(self.address)]
        elif not self.addresses or now - self.last_lookup > 15:
            self.addresses = powershell(ADDRESS, NAME=self.name).splitlines()
            self.last_lookup = now
        output = 'No IPv4 address for guest adapter'
        for address in self.addresses:
            with paramiko.SSHClient() as client:
                # The address is scoped to this VM's NIC on the local NAT switch.
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                try:
                    client.connect(address, port=self.port, username='root', pkey=self.auth_key,
                                   look_for_keys=False, allow_agent=False, timeout=5,
                                   banner_timeout=6, auth_timeout=8)
                except (OSError, paramiko.SSHException) as exc:
                    output = str(exc)
                    continue
                channel = client.get_transport().open_session(timeout=timeout)
                channel.settimeout(timeout)
                channel.set_combine_stderr(True)
                channel.exec_command(command)
                if data is not None:
                    channel.sendall(data)
                channel.shutdown_write()
                with channel.makefile('rb') as stream:
                    output = stream.read().decode(errors='replace')
                status = channel.recv_exit_status()
                self.log.write(output)
                if check and status:
                    raise RuntimeError(f'Guest command failed ({status}): {command}\n{output[-4000:]}')
                return status, output
        if check:
            raise RuntimeError(f'{self.name} SSH unavailable: {output}')
        return 255, output

    def disk_paths(self):
        _, rows = self.ssh("lsblk -e 2 -bdnro NAME,SIZE,TYPE | grep -Ev '^(nbd|loop|zram|ram)[0-9]'")
        disks = [line.split() for line in rows.splitlines() if line.endswith(' disk')]
        if len(disks) != 3:
            raise RuntimeError(f'Unexpected guest disk inventory: {disks}')
        devices = {int(size): '/dev/' + name for name, size, _ in disks}
        return devices[40 << 30], devices[32 << 30], devices[512 << 20]

    def setup_disks(self):
        self.prepare_guard = self.prepare_guard.format(count=3 if self.cross else 1)
        if not self.cross:
            return self.target_disk
        original, target, data = self.disk_paths()
        self.target_disk = target
        self.entry_options += ' --confirm-disk ' + target.split('/')[-1]
        script = self.prepare_guard + r'''
test "$(findmnt -n -o SOURCE /)" = "$old"1
test "$(blockdev --getsize64 "$target")" = 34359738368
test "$(blockdev --getsize64 "$data")" = 536870912
cd /root/ci-source
dd if=/dev/urandom of=/root/preserved.bin bs=1M count=2 status=none
printf 'label: gpt\n,\n' | sfdisk "$data"
udevadm settle
# Only the disposable witness disk is used for this rejection fixture.
mdadm --create /dev/md127 --metadata=1.2 --level=1 --raid-devices=2 --force --run "$data"1 missing
udevadm settle
mdadm --stop /dev/md127
udevadm settle
if bash reinstall.sh ubuntu 24.04 --dry-run --target-disk "$data" >/root/member.log 2>&1; then exit 1; fi
cat /root/member.log
grep -F 'linux_raid_member' /root/member.log
mdadm --zero-superblock "$data"1
udevadm settle
mkfs.ext4 -q "$data"1
mount "$data"1 /mnt
dd if=/dev/urandom of=/mnt/witness.bin bs=1M count=16 status=none
umount /mnt
before=$(sha256sum "$data" | cut -d' ' -f1)
printf 'label: gpt\nlabel-id: %s\n,\n' "$(sfdisk --disk-id "$data")" | sfdisk "$target"
udevadm settle
preview() { bash reinstall.sh ubuntu 24.04 --dry-run --target-disk "$1" --root-size 12GiB --data-size rest --data-mount /home; }
if preview "$target" > /root/duplicate.log 2>&1; then exit 1; fi
cat /root/duplicate.log
grep -F 'Ambiguous disk identity' /root/duplicate.log
if preview "$old"1 >/root/partition.log 2>&1; then exit 1; fi
grep -F 'whole disk' /root/partition.log
sfdisk --disk-id "$target" "$(cat /proc/sys/kernel/random/uuid)"
udevadm settle
if bash reinstall.sh ubuntu 24.04 --dry-run --target-disk "$target" --confirm-disk wrong >/root/mismatch.log 2>&1; then exit 1; fi
grep -F 'must match' /root/mismatch.log
# Capture both GPTs, the start of the partition and any boot records.
table_hash() {
    { head -c 4194304 "$target"; dd if="$target" bs=1M skip=32764 count=4 status=none; } | sha256sum
}
digest=$(table_hash)
preview "$target" | tee /root/preview.log
grep -F 'DRY RUN' /root/preview.log
grep -F 'DATA /home' /root/preview.log
test ! -e /reinstall-tmp
test "$digest" = "$(table_hash)"
test "$before" = "$(sha256sum "$data" | cut -d' ' -f1)"
echo "BASELINE $before $(sha256sum /root/preserved.bin | cut -d' ' -f1) $(sfdisk --disk-id "$old")"
'''
        setup = f'set -euo pipefail\nold={original} target={target} data={data}\n' + script
        _, output = self.ssh('bash -s', setup.encode(), timeout=240)
        _, self.data_hash, self.old_hash, self.old_id = output.strip().splitlines()[-1].split()
        self.evidence.update(witness_sha256=self.data_hash, original_file_sha256=self.old_hash,
                             preview_and_duplicate_rejection=True, raid_member_rejected=True, target_before=target)
        self.note(f'{self.firmware}: dry run, duplicate ID and partition rejection verified')
        return original

    def before_first_boot(self):
        if self.cross:
            _, self.target_disk, data = self.disk_paths()
            self.ssh(f'grep -Fq "Disk safety: verified {self.target_disk} before wipe" /reinstall.log')
            _, value = self.ssh(f'blkid -s PTUUID -o value {self.target_disk}')
            self.target_id = value.strip()
            if not self.target_id or self.target_id.lower() == self.old_id.lower():
                raise RuntimeError('Invalid new partition table UUID')
            self.ssh(f'test "$(sha256sum {data} | cut -d\' \' -f1)" = {self.data_hash}')
            self.evidence['installed_ptuuid'] = self.target_id

    def after_first_reboot(self):
        if not self.cross:
            return
        # Try the guest's own boot choice first. Do not silently force a pass.
        for _ in range(24):
            self.port = self.install_port
            if self.ssh(f'test -f {self.marker}', check=False)[0] == 0:
                self.evidence['boot_selection'] = 'automatic'
                return
            self.port = 22
            if self.ssh(f'test "$(hostname)" = {self.hostname} && test -f /root/preserved.bin',
                        check=False)[0] == 0:
                break
            time.sleep(5)
        else:
            raise RuntimeError('Neither original nor installed OS was reachable')
        if self.firmware != 'bios':
            raise RuntimeError('UEFI returned to the old disk')
        self.note('BIOS booted old disk; explicitly selecting new IDE disk in test firmware')
        self.evidence['boot_selection'] = 'manual IDE priority'
        self.ssh('nohup sh -c "sleep 2; poweroff" >/dev/null 2>&1 </dev/null &')
        powershell(r'''
            $vm=Get-VM -Id $env:REINSTALL_HV_ID
            $deadline=(Get-Date).AddMinutes(3)
            while ((Get-VM -Id $vm.Id).State -ne 'Off') {
                if ((Get-Date) -gt $deadline) { throw "Guest did not power off" }
                Start-Sleep -Seconds 3
            }
            $ide=@(Get-VMHardDiskDrive -VM $vm | Where-Object ControllerType -eq IDE |
                Sort-Object ControllerLocation)
            $old=Join-Path $env:REINSTALL_HV_WORK 'disk.vhdx'
            $new=Join-Path $env:REINSTALL_HV_WORK 'target.vhdx'
            if ($ide.Count -ne 2 -or $ide[0].Path -ne $old -or $ide[1].Path -ne $new) {
                throw 'Unexpected test VM IDE disks'
            }
            $ide | Remove-VMHardDiskDrive
            Add-VMHardDiskDrive -VM $vm -ControllerType IDE -ControllerNumber 0 -ControllerLocation 0 -Path $new
            Add-VMHardDiskDrive -VM $vm -ControllerType IDE -ControllerNumber 0 -ControllerLocation 1 -Path $old
            Start-VM -VM $vm | Out-Null
        ''', ID=self.vm_id, WORK=self.work)
        self.port = self.install_port

    def verify(self, phase):
        if self.cross:
            self.wait(f'test -f {self.marker} && echo NEW_ROOT', 'NEW_ROOT', 900)
            old, self.target_disk, data = self.disk_paths()
            self.ssh(f'''set -eu
test "$(blkid -s PTUUID -o value {self.target_disk})" = "{self.target_id}"
test "$(sfdisk --disk-id {old})" = "{self.old_id}"
test "$(sha256sum {data} | cut -d' ' -f1)" = "{self.data_hash}"
mkdir -p /run/old-root
mount -o ro,noload {old}1 /run/old-root
test "$(sha256sum /run/old-root/root/preserved.bin | cut -d' ' -f1)" = "{self.old_hash}"
umount /run/old-root
''', timeout=120)
            self.evidence.setdefault('integrity_checks', []).append(phase)
            self.note(f'{self.firmware}: {phase}: installed PTUUID, original file and entire witness disk verified')
        super().verify(phase)
        if self.force_cn:
            _, targets = self.ssh(r"""set -eu
apt-get indextargets --format '$(URI)' | grep -F '/dists/noble-security/' | sort -u
""")
            urls = targets.splitlines()
            mirrors = ('http://mirror.nju.edu.cn/ubuntu/', 'https://mirror.nju.edu.cn/ubuntu/')
            if not urls or any(not uri.startswith(mirrors) for uri in urls):
                raise RuntimeError(f'Unexpected Ubuntu noble-security targets: {urls}')
            self.note(f'{self.firmware}: {phase}: {len(urls)} noble-security targets use mirror.nju.edu.cn')

    def cold_start(self):
        powershell(r"""
            $vm=Get-VM -Id $env:REINSTALL_HV_ID
            $deadline=(Get-Date).AddMinutes(3)
            while ((Get-VM -Id $vm.Id).State -ne 'Off') {
                if ((Get-Date) -gt $deadline) { throw "Guest did not power off" }
                Start-Sleep -Seconds 3
            }
            Get-VMDvdDrive -VM $vm | Set-VMDvdDrive -Path $null
            Start-VM -VM $vm | Out-Null
        """, ID=self.vm_id)

    def close(self):
        self.log.close()


def verify_guest(firmware, args, work, revision):
    first = args.raid
    directory = work / firmware
    directory.mkdir()
    result = {'commit': revision, 'firmware': firmware, 'layout': args.layout,
              'port': HyperV.install_port, 'force_cn': args.force_cn, 'passed': False}
    vm = None
    try:
        vm = HyperV(firmware, args.source, directory, args.layout, args.base, revision, args.force_cn)
        vm.network = args.network
        vm.switch = args.switch
        vm.dns = args.dns
        if vm.network:
            vm.address = vm.network[10 if firmware == 'bios' else 11]
        vm.raid = first
        vm.cross = args.cross_disk or bool(first)
        vm.evidence = result
        vm.setup()
        vm.start()
        if first:
            from raid_hyperv import run_suite
            run_suite(vm, first, powershell)
        else:
            vm.prepare_install()
            vm.verify('first installed boot')
            vm.maintenance()
        result['passed'] = True
        if args.force_cn:
            result['security_mirror'] = 'mirror.nju.edu.cn'
        vm.note('FULL_INSTALL_BOOT_TEST_PASSED')
        vm.ssh('nohup sh -c "sleep 2; poweroff" >/dev/null 2>&1 </dev/null &')
    except Exception as exc:
        result['passed'] = False
        result['error'] = str(exc)[-4000:]
        print(f'{firmware}: {result["error"]}', flush=True)
    finally:
        (directory / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        if vm:
            vm.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path.cwd(), help='Git checkout containing the candidate')
    parser.add_argument('--ref', default='HEAD', help='Candidate commit or ref, resolved once before starting')
    parser.add_argument('--root', type=Path, default=Path(r'D:\reinstall-hyperv'))
    parser.add_argument('--base', type=Path, help='Ubuntu 24.04 cloud VHDX, defaults to ROOT/base.vhdx')
    parser.add_argument('--layout', choices=LAYOUTS, default='multi-rest')
    parser.add_argument('--force-cn', action='store_true',
                        help='Force China mode and verify effective Ubuntu security mirror')
    parser.add_argument('--cross-disk', action='store_true',
                        help='Use separate 40 GiB original, 32 GiB target and 512 MiB witness disks')
    parser.add_argument('--switch', default='Default Switch', help='Existing dedicated test switch')
    parser.add_argument('--network', type=ipaddress.IPv4Network, help='Dedicated /24, gateway .1, guests .10 and .11')
    parser.add_argument('--dns', type=ipaddress.IPv4Address, action='append', help='Static network DNS (repeatable)')
    parser.add_argument('--raid', choices=['0', '1'], help='Fresh dual-disk MD installation and conversion sequence')
    parser.add_argument('--serial', action='store_true', help='Run one VM at a time')
    args = parser.parse_args()
    if args.switch != 'Default Switch' or args.network or args.dns:
        if (args.switch == 'Default Switch' or not args.network or not args.network.is_private
                or args.network.prefixlen != 24 or not args.dns):
            parser.error('Use --switch, --network and --dns together for a dedicated private /24.')
    if os.name != 'nt' or not ctypes.windll.shell32.IsUserAnAdmin():
        parser.error('Run this script from an administrator PowerShell on a Windows Hyper-V host.')
    args.root = args.root.resolve()
    args.base = (args.base or args.root / 'base.vhdx').resolve()
    if args.base.suffix.lower() != '.vhdx' or not args.base.is_file():
        parser.error(f'Ubuntu cloud base VHDX not found: {args.base}')
    state = powershell(r"""
        $base=Get-VHD -Path $env:REINSTALL_HV_BASE
        if ($base.VhdType -eq 'Differencing' -or $base.Size -gt 32GB -or $base.Attached) {
            throw 'Use a detached, standalone cloud disk of at most 32 GiB.'
        }
        Get-VMSwitch -Name $env:REINSTALL_HV_SWITCH | Out-Null
    """, BASE=args.base, SWITCH=args.switch)
    if state:
        print(state)
    revision = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', args.ref + '^{commit}'],
        cwd=args.source, text=True).strip()
    work = args.root / f'{revision[:8]}-{uuid.uuid4().hex[:8]}'
    work.mkdir(parents=True, exist_ok=False)
    print(f'Testing {revision}\nVMs, virtual disks and logs: {work}', flush=True)
    with ThreadPoolExecutor(max_workers=1 if args.serial else 2) as pool:
        jobs = [pool.submit(verify_guest, mode, args, work, revision) for mode in ('bios', 'uefi')]
        results = [job.result() for job in jobs]
    summary = {'commit': revision, 'passed': all(r['passed'] for r in results), 'results': results}
    (work / 'result.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(f'Report: {work / "result.json"}', flush=True)
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
