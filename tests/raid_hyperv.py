# Destructive test only in freshly created disposable Hyper-V guests.
import json
import time
from install_boot import LAYOUTS

# Attached disks are selected by unique capacities in an isolated VM. The
# guest controls all partitioning. Host disk paths are never passed to Linux.
FAULT = r'''
$vm=Get-VM -Id $env:REINSTALL_HV_ID
$dir=$env:REINSTALL_HV_WORK
$until=(Get-Date).AddMinutes(3)
while((Get-VM -Id $vm.Id).State -ne 'Off'){
    if((Get-Date) -gt $until){throw 'Poweroff timed out'}
    Start-Sleep 2
}
$paths=@('disk.vhdx','target.vhdx','copy-0.vhdx','copy-1.vhdx') | ForEach-Object {Join-Path $dir $_}
$drives=@(Get-VMHardDiskDrive -VM $vm | Where-Object {$_.Path -in $paths})
$i=[int]$env:REINSTALL_HV_INDEX
$expected=if($i -eq 0){@($paths[0],$paths[1])}else{@($paths[$i+1])}
if(Compare-Object @($drives.Path) $expected){throw 'Unexpected member disks'}
# The seed DVD can occupy SCSI location 1 even after ejecting the ISO.
# Preserve the two real member slots independently of the remaining drives.
$record=Join-Path $dir 'member-slots.json'
if($i -eq 0){
    $slots=foreach($j in 0,1){
        $d=$drives | Where-Object Path -eq $paths[$j]
        [pscustomobject]@{type=[string]$d.ControllerType; number=$d.ControllerNumber; slot=$d.ControllerLocation}
    }
    $slots | ConvertTo-Json | Set-Content -LiteralPath $record
}
$slots=Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
if($slots.Count -ne 2){throw 'Missing member slot data'}
if($i -lt 2){[IO.File]::Copy($paths[$i],$paths[$i+2],$false)}
$drives | Remove-VMHardDiskDrive
foreach($j in 0,1){
    if($i -lt 2 -and $j -ne 0){continue}
    $file=if($i -lt 2){$paths[$i+2]}else{$paths[$j]}
    $slot=$slots[$j]
    Add-VMHardDiskDrive -VM $vm -ControllerType $slot.type -ControllerNumber $slot.number -ControllerLocation $slot.slot -Path $file
}
Start-VM -VM $vm | Out-Null
'''


def run_suite(vm, first, powershell):
    vm.wait('test -f /var/lib/cloud/instance/boot-finished && echo READY', 'READY', 900)
    vm.ssh('set -eu\n' + vm.prepare_guard.format(count=4) + '\ncommand -v mdadm')
    def disks():
        _, out = vm.ssh('lsblk -e 2 -dnbr -o NAME,SIZE,TYPE')
        rows = [line.split() for line in out.splitlines() if line.endswith(' disk')]
        if len(rows) != 4:
            raise RuntimeError('Unexpected disk set')
        devices = {int(size): '/dev/' + name for name, size, _ in rows}
        return [devices[x] for x in (40 << 30, 32 << 30, 512 << 20, 768 << 20)]

    a, b, d, e = disks()
    vm.ssh(f'''set -eu
test "$(findmnt -nro SOURCE /)" = {a}1
for d in {d} {e}; do printf 'label: gpt\\n,384M\\n' | sfdisk "$d"; done
udevadm settle
mdadm --create /dev/md105 --run --level=1 --raid-devices=2 {d}1 {e}1
mkfs.ext4 -F /dev/md105
mount /dev/md105 /mnt
dd if=/dev/urandom of=/mnt/test.bin bs=1M count=8 status=none
umount /mnt
mdadm --wait /dev/md105 || test "$(cat /sys/block/md105/md/sync_action)" = idle
mdadm --stop /dev/md105
sync''', timeout=180)

    def witness():
        _, out = vm.ssh("lsblk -e 2 -dnbr -o NAME,SIZE,TYPE | awk '$3==\"disk\" && ($2==536870912 || $2==805306368){print $2,$1}' | sort -n | while read size disk; do sha256sum /dev/$disk | cut -d' ' -f1; done", timeout=120)
        values = out.strip().splitlines()
        if len(values) != 2 or any(len(v) != 64 for v in values):
            raise RuntimeError('Witness missing')
        return values

    before = vm.evidence['witness'] = witness()
    stages = vm.evidence['stages'] = []
    def report():
        (vm.work / 'progress.json').write_text(json.dumps(vm.evidence, indent=2))
    def check(phase, degraded=False):
        vm.wait(f'test -f {vm.marker} && echo INSTALLED', 'INSTALLED', 420)
        if witness() != before:
            raise RuntimeError('Non-target array changed')
        cmd = f'''set -eu
. /etc/os-release
test "$VERSION_ID" = 24.04
cat /proc/mdstat
lsblk -o NAME,TYPE,SIZE,MOUNTPOINT
test "$(cat {vm.marker})" = "{tag}"
grub-script-check /boot/grub/grub.cfg
'''
        for mount, size in mounts:
            cmd += f'''dev=$(findmnt -nr -o SOURCE -M {mount})
test -b "$dev"
test "$(findmnt -nr -o FSTYPE -M {mount})" = ext4
grep -F "UUID=$(blkid -s UUID -o value "$dev") {mount} " /etc/fstab
'''
            if size:
                cmd += f'test "$(blockdev --getsize64 "$dev")" = {size << 30}\n'
            if level != 'none':
                expect = '1' if mount == '/boot' else level
                cmd += f'''sys=/sys/block/$(lsblk -dnro KNAME "$dev")/md
test "$(cat "$sys/level")" = raid{expect}
test "$(cat "$sys/raid_disks")" = 2
test "$(cat "$sys/degraded" 2>/dev/null || echo 0)" = {int(degraded)}
'''
            else:
                cmd += 'test "$(lsblk -dnro TYPE "$dev")" = part\n'
            cmd += f'echo ok >{mount}/.raid-test\n'
        if vm.firmware == 'uefi' and not degraded:
            cmd += 'test -d /sys/firmware/efi && mountpoint -q /boot/efi\n'
            if level != 'none':
                cmd += 'mountpoint -q /boot/efi2\ncmp /boot/efi/EFI/ubuntu/grub.cfg /boot/efi2/EFI/ubuntu/grub.cfg\n'
        if vm.firmware == 'bios':
            cmd += 'test ! -d /sys/firmware/efi\n'
        if vm.force_cn and not degraded:
            cmd += "apt-get indextargets --format '$(URI)' | grep -F 'mirror.nju.edu.cn/ubuntu/dists/noble-security/'\n"
        vm.ssh(cmd)
        _, boot_id = vm.ssh('cat /proc/sys/kernel/random/boot_id')
        if boot_id.strip() == vm.last_boot_id:
            raise RuntimeError('Boot ID unchanged')
        vm.last_boot_id = boot_id.strip()
        stage['checks'][phase] = vm.last_boot_id
        report()
        vm.note(f'{vm.firmware}: {tag}: {phase}, mounts and unrelated RAID disks verified')

    vm.verify = check
    sequence = [('1','1'),('same','1'),('0','0')] if first == '1' else [
        ('0','0'),('same','0'),('1','1'),('none','none')]
    for index, (option, level) in enumerate(sequence):
        tag = f'{first}-{index}-{option}'
        stage = {'case': tag, 'expected': level, 'checks': {}}
        stages.append(stage)
        report()
        vm.note(f'{vm.firmware}: starting {tag}')
        a, b, d, e = disks()
        vm.ssh('mkdir -p /root/ci-source')
        vm.ssh('tar -xzf - -C /root/ci-source', (vm.work / 'source.tar.gz').read_bytes(), timeout=120)
        vm.ssh('cat >/root/ci-source/ci-key.pub', vm.key.with_suffix('.pub').read_bytes())
        opts = f'--raid {option}'
        if option != 'same':
            opts += f' --raid-disks {a},{b}'
        if index:
            opts += ' --rebuild-raid'
        if option == 'none':
            opts += f' --target-disk {a}'
        layout = LAYOUTS['multi-rest']
        mounts = [('/',12),('/boot',2),('/home',2),('/opt',3),('/data',0)]
        if option == 'same':
            layout = '--root-size rest'
            mounts = [('/',0),('/boot',2)]
        if option == 'none':
            layout = '--root-size 12GiB --data-size rest --data-mount /home'
            mounts = [('/',12),('/boot',2),('/home',0)]
        script = f'''set -euo pipefail
trap 'if [ "$?" != 0 ]; then echo CI_INSTALL_FAILED; fi' EXIT
test "$(systemd-detect-virt)" = microsoft
cd /root/ci-source
dry() {{ bash reinstall.sh ubuntu 24.04 --dry-run "$@"; }}
if dry --raid 1 --raid-disks {a},{a}; then exit 31; fi
if dry --raid 0 --raid-disks {a},{d} --rebuild-raid; then exit 32; fi
'''
        if index:
            script += f'if dry --raid 0 --raid-disks {a},{b}; then exit 33; fi\n'
        script += f'''dry {opts} {layout}
bash reinstall.sh ubuntu 24.04 --username root --ssh-key /root/ci-source/ci-key.pub --ssh-port {vm.install_port} {opts} {layout} {vm.entry_options} --hold 2 </dev/null
echo CI_PREPARE_DONE
'''
        vm.ssh('cat >/root/ci-prepare.sh', script.encode())
        vm.ssh('nohup bash /root/ci-prepare.sh >/root/ci-prepare.log 2>&1 </dev/null &')
        vm.wait('tail -15 /root/ci-prepare.log', 'CI_PREPARE_DONE', 600)
        vm.note('IPv4 Address: ' + vm.addresses[0])
        _, prep = vm.ssh('cat /root/ci-prepare.log')
        (vm.work / (tag + '-prepare.log')).write_text(prep, encoding='utf-8')
        vm.ssh('nohup sh -c "sleep 2; reboot" >/dev/null 2>&1 </dev/null &')
        vm.use_installer_port()
        time.sleep(15)
        vm.wait('test -f /etc/alpine-release && { tail -12 /reinstall.log; '
                'if grep -iq "hold 2" /reinstall.log; then echo CI_INSTALL_DONE; '
                'elif grep -Fq "***** ERROR *****" /reinstall.log; then echo CI_INSTALL_FAILED; fi; }',
                'CI_INSTALL_DONE', 1800)
        _, log = vm.ssh('cat /reinstall.log')
        (vm.work / (tag + '.log')).write_text(log, encoding='utf-8')
        if log.count('before wipe') < 2 or witness() != before:
            raise RuntimeError('Missing guard evidence or witness mismatch')
        vm.ssh(f'set -e; chroot /os grub-script-check /boot/grub/grub.cfg; echo {tag} >/os{vm.marker}; sync')
        vm.ssh('nohup sh -c "sleep 2; reboot" >/dev/null 2>&1 </dev/null &')
        time.sleep(15)
        check('first boot')
        vm.maintenance()
        if level != 'none':
            vm.wait('if ! grep -Eq "resync|recovery|reshape|DELAYED|PENDING" /proc/mdstat; then echo SYNCED; fi', 'SYNCED', 900)
        if first == '0' and option == '1':
            for i in range(3):
                vm.ssh('nohup sh -c "sleep 2; poweroff" >/dev/null 2>&1 </dev/null &')
                powershell(FAULT, ID=vm.vm_id, WORK=vm.work, INDEX=i)
                check(['only first disk','only second disk','restored pair'][i], i < 2)
