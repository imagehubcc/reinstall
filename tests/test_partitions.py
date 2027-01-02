#!/usr/bin/env python3
"""Offline tests: execute real shell functions; mock every disk-writing command."""
import os
from pathlib import Path
import shlex
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELL = shlex.split(os.environ.get('PARTITION_SHELL', 'bash'))
TRANS = (ROOT / 'trans.sh').read_text(encoding='utf-8').split('# 脚本入口')[0]
ENTRY = (ROOT / 'reinstall.sh').read_text(encoding='utf-8')
FORMATTER_MOCKS = '''
mock_bin=$(mktemp -d)
trap 'rm -rf "$mock_bin"' EXIT
for fs in fat ext4; do
    cat >"$mock_bin/mkfs.$fs" <<'MOCK'
#!/bin/sh
echo "FORMAT $*"
MOCK
    chmod +x "$mock_bin/mkfs.$fs"
done
PATH="$mock_bin:$PATH"
'''


def run(code, *, trans=False):
    prefix = (TRANS + '\n') if trans else 'set -e\n'
    result = subprocess.run(
        SHELL + ['-s'], input=(prefix + '. ./partition-layout.sh\n' + code).encode('utf-8'),
        cwd=ROOT, capture_output=True,
    )
    result.stdout = result.stdout.decode('utf-8', errors='replace').replace('\r\n', '\n')
    result.stderr = result.stderr.decode('utf-8', errors='replace').replace('\r\n', '\n')
    return result


class Partitions(unittest.TestCase):
    def ok(self, code, expected=None, **kwargs):
        result = run(code, **kwargs)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        if expected is not None:
            self.assertEqual(result.stdout.strip(), expected)
        return result.stdout

    def bad(self, code, message=None, **kwargs):
        result = run(code, **kwargs)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        if message:
            self.assertIn(message, result.stderr)
        return result

    def test_raid_cli(self):
        base = '. ./raid-layout.sh\nraid_level=0 raid_disks=a,b\n'
        for opts in ('', 'raid_level=1 raid_rebuild=1', 'raid_level=same raid_disks= raid_rebuild=1',
                     'raid_level=none raid_rebuild=1 target_given=1'):
            self.ok(base + opts + '\nraid_options')
        for opts in ('raid_level=5', 'raid_disks=a,a', 'raid_disks=a,b,c', 'raid_disks=a,',
                     'raid_level=none', 'raid_level=same', 'target_given=1', 'confirm_disk=b'):
            self.bad(base + opts + '\nraid_options')

    def test_raid_pairs(self):
        base = '. ./raid-layout.sh\nraid_pairs <<EOF\nA 2 id raid1 0 1.2 1024 1\n'
        self.ok(base + 'B 2 id raid1 1 1.2 1024 1\nEOF')
        for row in ('', 'A 3 id raid1 1 1.2 1024 1', 'B 2 id raid1 0 1.2 1024 1',
                    'B 2 other raid1 1 1.2 1024 1', 'B 2 id raid0 1 1.2 1024 1'):
            self.bad(base + row + '\nEOF')

    def test_raid_capacity(self):
        base = '''
. ./disk-guard.sh
. ./raid-layout.sh
xda=sda rdb=nvme0n1 part_boot_size=2GiB
blockdev() { if [ "$2" = /dev/sda ]; then echo 42949672960; else echo 34359738368; fi; }
is_efi() { return 0; }
'''
        self.ok(base + 'raid_part "$rdb" 3; raid_part "$xda" 2', '/dev/nvme0n1p3\n/dev/sda2')
        for level, root in [(0, 60408), (1, 30204), ('none', 38398)]:
            out = self.ok(base + f'raid_level={level}\nraid_plan')
            self.assertIn(f'/ {root} MiB', out)
        self.bad(base + 'raid_level=1 part_root_size=31GiB\nraid_plan', 'capacity')
        self.bad(base + 'raid_level=1 part_boot_size=0\nraid_plan', 'separate')
        self.bad(base + 'raid_level=1 part_data_size=rest\nraid_plan', 'specify')
        out = self.ok(base + 'raid_level=0 part_data_specs=1GiB:/home,rest:/opt part_root_size=10GiB\nraid_plan')
        self.assertIn('/opt 49140 MiB', out)

    def test_unreadable_scsi_serial(self):
        self.ok("""
. ./disk-guard.sh
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
mkdir "$dir/device"
echo 12345 > "$dir/size"
echo id > "$dir/device/wwid"
expected=$(dg_fingerprint_dir "$dir" gpt)
echo serial > "$dir/device/serial"
with_serial=$(dg_fingerprint_dir "$dir" gpt)
[ "$expected" != "$with_serial" ]
sha256sum() {
    if [ "$key" = device/serial ]; then return 1; fi
    command sha256sum
}
[ "$expected" = "$(dg_fingerprint_dir "$dir" gpt)" ]
rm "$dir/device/wwid"
if dg_fingerprint_dir "$dir" gpt; then exit 1; fi
""")

    def test_disk_guard(self):
        guard = """
. ./disk-guard.sh
dg_disks() { echo sda; echo sdb; }
dg_ptuuid() { if [ "$1" = sdb ]; then echo wanted; else echo other; fi; }
dg_fingerprint() { echo expected; }
dg_writable() { :; }
dg_check_members() { :; }
dg_count=2 dg_id=wanted dg_hash=expected disk_guard=1 xda=sdb
"""
        self.ok(guard + 'dg_resolve', 'sdb')
        self.ok(guard + 'dg_before_wipe')
        self.bad(guard + 'xda=sda; dg_before_wipe', 'changed before wipe')
        self.bad(guard + 'dg_ptuuid() { echo wanted; }; dg_resolve', 'Ambiguous')
        self.bad(guard + 'dg_id=missing; dg_resolve', 'missing')
        self.bad(guard + 'dg_count=3; dg_resolve', 'count changed')
        self.bad(guard + 'dg_hash=wrong; dg_resolve', 'Hardware identity')
        self.bad(guard + 'dg_id=; dg_ptuuid() { :; }; dg_resolve', 'Ambiguous')
        self.bad(guard + 'dg_confirm </dev/null', 'not confirmed')
        self.bad(guard + 'confirm_disk=sdb; dg_confirm', 'must match')
        self.bad(guard + 'confirm_disk=sda target_given=1; dg_confirm', 'must match')
        self.ok(guard + 'confirm_disk=sdb target_given=1; dg_confirm')
        self.ok(guard + 'echo sdb | dg_confirm')
        self.ok(guard + 'dg_count=1; dg_confirm </dev/null')
        for signature in ['linux_raid_member', 'LVM2_member', 'isw_raid_member', 'zfs_member', 'crypto_LUKS', 'btrfs']:
            self.bad(guard + 'dg_check_signature /dev/sdb1 ' + signature, 'Protected member')

    def test_units(self):
        for value, mib in [('300GiB', 307200), ('300GB', 286103), ('2TiB', 2097152),
                           ('512MiB', 512), ('1TB', 953675), ('8G', 8192), ('9MB', 9)]:
            with self.subTest(value=value):
                self.ok(f'cp_size_mib {value}', str(mib))

    def test_invalid_sizes(self):
        for value in ['', '0GiB', '-1GiB', '1.5GiB', '08GiB', '1', '1g',
                      '999999999TiB', '1GiB;id', '1GiB\n2GiB', "8GiB\n';id", '8GiB\n']:
            with self.subTest(value=value):
                self.bad('cp_size_mib ' + shlex.quote(value))

    def test_efi_rest_layout(self):
        self.ok('''
part_root_size=300GiB part_boot_size=2GiB part_data_size=rest
cp_plan 1048576 efi 2048
echo "$p_boot_num:$p_root_num:$p_installer_num:$p_root_start:$p_root_end:$p_data_end:$part_data_mount"
''', '2:3:4:2561:309761:1048575:/data')

    def test_root_size_is_fully_configurable(self):
        for size, mib in [('8GiB', 8192), ('64GiB', 65536), ('100GiB', 102400),
                          ('500GiB', 512000), ('900GB', 858307)]:
            with self.subTest(size=size):
                self.ok(f'''part_root_size={size} part_data_size=rest
cp_plan 1048576 efi 2048
echo "$((p_root_end - p_root_start))"
''', str(mib))

    def test_auto_root_and_explicit_rest(self):
        for mode, start in [('efi', 2561), ('bios', 2050)]:
            for root in ['', 'part_root_size=rest']:
                with self.subTest(mode=mode, root=root):
                    self.ok(f'''{root}
part_boot_size=2GiB
cp_plan 32768 {mode} 2048
echo "$p_root_start:$p_root_initial_end:$p_root_end:$p_data"
''', f'{start}:30719:32767:0')

    def test_incomplete_options_have_consistent_defaults(self):
        cases = [
            ('part_data_size=1GiB', 'rest:31743:32767:/data'),
            ('part_root_size=8GiB part_data_mount=/data', '8192:8194:32767:/data'),
            ('part_root_size=rest part_data_size=1GiB', 'rest:31743:32767:/data'),
            ('part_boot_size=0 part_data_size=0', 'rest:32767:32767:'),
        ]
        for options, expected in cases:
            with self.subTest(options=options):
                self.ok(options + '''; cp_validate; cp_plan 32768 bios 2048
cp_plan 32768 bios 2048
echo "$p_root:$p_root_end:$p_data_end:${part_data_mount:-}"
''', expected)
        self.bad('part_data_size=rest; cp_validate', 'specify --root-size SIZE')
        self.bad('part_data_mount=/srv/storage; cp_validate', 'specify --root-size SIZE')
        self.bad('part_root_size=rest part_data_size=rest; cp_validate', 'both use rest')
        self.bad('part_root_size=rest part_data_mount=/data; cp_validate', 'both use rest')
        self.bad('part_data_size=0 part_data_mount=/data; cp_validate', 'conflicts')
        self.bad('part_boot_size=2GiB; cp_plan 11000 efi 2048', 'temporary image')
        self.bad('part_data_size=30GiB; cp_plan 32768 bios 2048', '8GiB remains')

    def test_grow_root_after_removing_installer(self):
        for fsck_code in [0, 1, 4]:
            code = f'''
part_boot_size=2GiB part_data_size=1GiB xda=vda dev_os=/dev/vda3
cp_plan 32768 bios 2048
apk() {{ :; }}
update_part() {{ :; }}
parted() {{ echo "PARTED $*"; }}
e2fsck() {{ echo CHECK; return {fsck_code}; }}
resize2fs() {{ echo "GROW $*"; }}
xda() {{ echo "vda$1"; }}
'''
            if fsck_code == 4:
                result = self.bad(code + 'cp_finish_partitions', 'filesystem check failed')
                self.assertNotIn('resizepart', result.stdout)
                self.assertNotIn('GROW', result.stdout)
            else:
                trace = self.ok(FORMATTER_MOCKS + code + 'cp_finish_partitions')
                self.assertLess(trace.index('rm 4'), trace.index('resizepart 3 31743MiB'))
                self.assertLess(trace.index('resizepart'), trace.index('GROW /dev/vda3'))
                self.assertLess(trace.index('GROW'), trace.index('mkpart DATA'))

    def test_multiple_data_layouts_and_rest_order(self):
        for mode, root_start in [('efi', 2561), ('bios', 2050)]:
            for specs in ['2GiB:/home,3GiB:/opt,rest:/data',
                          'rest:/data,2GiB:/home,3GiB:/opt']:
                self.ok(f'''part_root_size=8GiB part_boot_size=2GiB
part_data_specs={specs}
cp_plan 32768 {mode} 2048
cp_plan 32768 {mode} 2048
echo "$p_data_plan"
''', f'4:/home:{root_start+8192}:{root_start+10240}\n'
                      f'5:/opt:{root_start+10240}:{root_start+13312}\n'
                      f'6:/data:{root_start+13312}:32767')
        self.ok('''part_root_size=rest part_data_specs=1GiB:/home,2GiB:/opt
cp_plan 32768 bios 2048
echo "$p_root_end:$p_data_fixed:$p_data_count:$p_data_end"
''', '29695:3072:2:32767')
        self.ok('''part_data_specs=1GiB:/home,2GiB:/opt
cp_plan 32768 bios 2048
echo "$p_root_end:$p_data_fixed:$p_data_count:$p_data_end"
''', '29695:3072:2:32767')
        self.ok('part_root_size=rest; cp_plan 32768 bios 2048; echo "$p_root_end:$p_data_count"', '32767:0')

    def test_multiple_data_rejects_conflicts(self):
        for specs in ['1GiB:/home,1GiB:/home', '1GiB:/home,1GiB:/home/alice',
                      '1GiB:/home/alice,1GiB:/home', 'rest:/home,rest:/opt',
                      '1GiB:/opt,1GiB:/etc', '1GiB:/opt,0:/home',
                      '1GiB:/opt,1GiB:/data;id', '1GiB:/opt,', '1GiB:/opt,,1GiB:/home']:
            with self.subTest(specs=specs):
                self.bad('part_root_size=8GiB part_data_specs=' + shlex.quote(specs) + '; cp_plan 32768 bios 2048')
        self.bad('part_data_specs=rest:/home; cp_validate', 'specify --root-size SIZE')
        self.bad('part_root_size=rest part_data_specs=rest:/home; cp_validate', 'both use rest')
        self.bad('part_root_size=8GiB part_data_specs=1GiB:/home part_data_mount=/opt; cp_validate', 'mix')
        self.bad('part_root_size=8GiB part_data_specs=30GiB:/home,2GiB:/opt; cp_plan 32768 bios 2048', 'exceed disk')

    def test_multiple_fstab_and_path_checks(self):
        self.ok('''
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/etc" "$tmp/home" "$tmp/opt"
printf 'UUID=OLD /home ext4 defaults 0 2\\nUUID=OLD /opt ext4 defaults 0 2\\n# keep comment\\n' >"$tmp/etc/fstab"
p_data_plan='4:/home:100:200
5:/opt:200:300'
dev_os=/dev/vda3
xda() { echo "vda$1"; }
lsblk() { case "$*" in *vda3) echo ROOT;; *vda4) echo HOME;; *vda5) echo OPT;; esac; }
cp_check_data_paths "$tmp"
cp_write_fstab "$tmp"
cp_write_fstab "$tmp"
grep -Fxq 'UUID=HOME /home ext4 defaults 0 2' "$tmp/etc/fstab"
grep -Fxq 'UUID=OPT /opt ext4 defaults 0 2' "$tmp/etc/fstab"
[ "$(grep -c ' /home ' "$tmp/etc/fstab")" = 1 ]
[ "$(grep -c ' /opt ' "$tmp/etc/fstab")" = 1 ]
rm -r "$tmp/opt"
touch "$tmp/opt"
if cp_check_data_paths "$tmp"; then exit 1; fi
rm "$tmp/opt"
ln -s "$tmp/home" "$tmp/opt"
# Git Bash may emulate directory symlinks as copies. Linux/ash checks the link.
if [ -L "$tmp/opt" ]; then
    if cp_check_data_paths "$tmp"; then exit 1; fi
fi
''')

    def test_bios_no_boot_fixed_data(self):
        self.ok('''
part_root_size=300GiB part_data_size=100GiB
cp_plan 1048576 bios 2048
echo "$p_boot_num:$p_root_num:$p_installer_num:$p_root_start:$p_root_end:$p_data_end"
''', '0:2:3:2:307202:409602')

    def test_no_data_and_no_boot(self):
        self.ok('''
part_root_size=8GiB part_boot_size=0
cp_plan 16384 efi 2048
echo "$p_data:$p_boot_num:$p_root_num:$p_root_end:$p_data_end"
''', '0:0:2:8705:8705')

    def test_rejects_insufficient_disk(self):
        self.bad('part_root_size=300GiB; cp_plan 307200 efi 2048', 'temporary image')
        self.bad('part_root_size=8GiB part_data_size=20GiB; cp_plan 16384 bios 2048', 'exceed disk')
        self.bad('part_root_size=8GiB part_data_size=rest; cp_plan 9000 efi 100', '1GiB remains')

    def test_validates_roles(self):
        for options in ['part_root_size=7GiB', 'part_root_size=8GiB part_boot_size=100MiB',
                        'part_root_size=8GiB part_efi_size=50MiB',
                        'part_root_size=8GiB part_data_size=500MiB']:
            self.bad(options + '; cp_validate')
        self.bad('part_root_size=8GiB part_efi_size=512MiB; cp_plan 16384 bios 2048', 'UEFI')

    def test_mount_path_validation(self):
        for path in ['/', '/boot', '/boot/efi', '/etc/a', '/var/lib', '/root', '/usr',
                     '/dev', '/sys', '/data/../etc', '//data', '/data/', '/data x',
                     "/data'", '/data;id', 'data']:
            with self.subTest(path=path):
                self.bad('part_root_size=8GiB part_data_size=rest part_data_mount=' +
                         shlex.quote(path) + '; cp_validate')
        for path in ['/data', '/srv/storage', '/home']:
            self.ok(f'part_root_size=8GiB part_data_size=rest part_data_mount={path}; cp_validate')

    def test_target_gate(self):
        self.ok('distro=ubuntu releasever=24.04 basearch=x86_64 cloud_image=1 part_root_size=8GiB; cp_check_target')
        for target in ['distro=debian releasever=12 basearch=x86_64 cloud_image=1',
                       'distro=ubuntu releasever=22.04 basearch=x86_64 cloud_image=1',
                       'distro=ubuntu releasever=24.04 basearch=aarch64 cloud_image=1',
                       'distro=ubuntu releasever=24.04 basearch=x86_64 cloud_image=0']:
            self.bad(target + ' part_root_size=8GiB; cp_check_target', 'Supported target')

    def test_alpine_runtime_without_basearch(self):
        self.ok('''
unset basearch
uname() { echo x86_64; }
distro=ubuntu releasever=24.04 cloud_image=1 part_root_size=64GiB
cp_check_target
''')
        self.bad('''
unset basearch
uname() { echo aarch64; }
distro=ubuntu releasever=24.04 cloud_image=1 part_root_size=64GiB
cp_check_target
''', 'Supported target')

    def test_custom_validation_runs_after_rescue_ssh(self):
        runtime = (ROOT / 'trans.sh').read_text(encoding='utf-8').split('# 脚本入口', 1)[1]
        ssh_ready = runtime.rindex('setup-sshd')
        validation = runtime.index("cp_check_target || error_and_exit")
        self.assertLess(ssh_ready, validation)
        self.assertLess(validation, runtime.index('# 正式运行重装'))

    def test_module_survives_actual_switch_root_transfer_hook(self):
        # Execute the real upstream transfer loop, with fixture source paths.
        hook = ENTRY.split('        for dir in /configs /custom_drivers; do', 1)[1].split('\nEOF', 1)[0]
        hook = 'for dir in "$initrd/configs" "$initrd/custom_drivers"; do' + hook
        hook = hook.replace('\\$', '$')
        runtime = (ROOT / 'trans.sh').read_text(encoding='utf-8').split('# 脚本入口', 1)[1]
        self.assertIn('. /configs/partition-layout.sh', runtime)
        self.assertIn('cp_embed_installer "$custom_bundle_dir" "$initrd_dir"', ENTRY)
        self.ok('''
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
initrd=$tmp/initrd sysroot=$tmp/sysroot
mkdir -p "$initrd" "$sysroot"
cp_embed_installer . "$initrd"
[ -f "$initrd/trans.sh" ]
''' + hook + '''
[ -f "$sysroot/configs/partition-layout.sh" ]
cmp ./partition-layout.sh "$sysroot/configs/partition-layout.sh"
unset CUSTOM_PARTITION_API
. "$sysroot/configs/partition-layout.sh"
[ "$CUSTOM_PARTITION_API" = 2 ]
''')

    def test_capacity_validation_precedes_wipe(self):
        result = self.bad('''
custom_partition=1 distro=ubuntu releasever=24.04 basearch=x86_64 cloud_image=1 part_root_size=300GiB xda=vda
get_disk_size() { echo 10737418240; }
get_cloud_image_part_size() { echo 2GiB; }
is_efi() { return 0; }
error_and_exit() { echo "$*" >&2; exit 9; }
cp_create() { echo UNSAFE_WRITE; }
create_part
''', 'disk has not been wiped', trans=True)
        self.assertNotIn('UNSAFE_WRITE', result.stdout)

    def test_multiple_invalid_options_never_reach_wipe(self):
        for specs in ['rest:/home,rest:/opt', '1GiB:/home,1GiB:/home/alice',
                      '30GiB:/home,3GiB:/opt']:
            result = self.bad('''
custom_partition=1 distro=ubuntu releasever=24.04 basearch=x86_64 cloud_image=1 part_root_size=8GiB xda=vda
part_data_specs=''' + shlex.quote(specs) + '''
get_disk_size() { echo 34359738368; }
get_cloud_image_part_size() { echo 2GiB; }
is_efi() { return 0; }
error_and_exit() { echo "$*" >&2; exit 9; }
cp_create() { echo UNSAFE_WRITE; }
create_part
''', 'disk has not been wiped', trans=True)
            self.assertNotIn('UNSAFE_WRITE', result.stdout)

    def test_create_and_finish_roles(self):
        trace = self.ok(FORMATTER_MOCKS + '''
part_root_size=300GiB part_boot_size=2GiB part_data_size=rest xda=nvme0n1
cp_plan 1048576 efi 2048
is_efi() { return 0; }
is_digit() { case "$1" in *[!0-9]*) return 1;; esac; }
_xda() { echo "${xda}p$1"; }
apk() { :; }
update_part() { :; }
wipefs() { echo "WIPE $*"; }
parted() { echo "PARTED $*"; }
cp_create
echo "DEVICES $dev_os $dev_boot $dev_installer"
cp_finish_partitions
''', trans=True)
        self.assertIn('DEVICES /dev/nvme0n1p3 /dev/nvme0n1p2 /dev/nvme0n1p4', trace)
        self.assertIn('PARTED /dev/nvme0n1 -s -- rm 4', trace)
        self.assertIn('mkpart DATA ext4 309761MiB 1048575MiB', trace)
        self.assertNotIn('resizepart', trace)
        self.assertLess(trace.index('rm 4'), trace.index('mkpart DATA'))

    def test_original_partition_path(self):
        trace = self.ok(FORMATTER_MOCKS + '''
custom_partition=0 distro=ubuntu cloud_image=1 xda=vda
info() { :; }
apk() { :; }
is_use_cloud_image() { return 0; }
is_efi() { return 0; }
get_cloud_image_part_size() { echo 2GiB; }
update_part() { :; }
xda() { echo "vda$1"; }
wipefs() { echo "WIPE $*"; }
parted() { echo "PARTED $*"; }
cp_prepare() { echo WRONG_CUSTOM_PATH; exit 10; }
create_part
''', trans=True)
        self.assertNotIn('WRONG_CUSTOM_PATH', trace)
        self.assertIn('ext4 -2GiB 100%', trace)

    def test_installer_partition_cleanup(self):
        cleanup = TRANS.split('info "Delete installer partition"', 1)[1].split('info "Re-mount disk"', 1)[0]
        mocks = """
xda=nvme0n1
xda() { [ "$1" = installer ] && echo nvme0n1p12; }
apk() { :; }
parted() { echo "PARTED $*"; }
update_part() { echo UPDATE; }
resize_after_install_cloud_image() { echo RESIZE; }
cp_finish_partitions() { echo CUSTOM; }
"""
        self.ok(mocks + cleanup, 'PARTED /dev/nvme0n1 -s -- rm 12\nUPDATE\nRESIZE')
        self.ok(mocks + 'custom_partition=1\n' + cleanup, 'CUSTOM')

    def entry_parser(self):
        definitions = ENTRY.split('get_long_opts_generic() {', 1)[1].split('# 脚本入口', 1)[0]
        first_scan = ENTRY.split('# 整理参数\n', 1)[1].split('# 初始化重要变量', 1)[0]
        # Both getopt passes precede host initialization. Skip straight to option handling.
        second_scan = ENTRY[ENTRY.index('eval set -- "$OPTS2_STR"'):ENTRY.index('# 检查必须的参数')]
        stubs = '''
del_empty_lines() { sed '/^[[:space:]]*$/d'; }
verify_os_name() {
    distro=$1
    shift
    [ "$#" -eq 1 ] && [ "$1" = 24.04 ]
}
'''
        return stubs + 'get_long_opts_generic() {' + definitions + first_scan + second_scan

    @unittest.skipIf('ash' in SHELL, 'Entry CLI uses Bash, not the Alpine runtime shell')
    def test_cli_parser(self):
        parser = self.entry_parser()
        self.ok('''
is_in_windows() { return 1; }
set -- ubuntu 24.04 --kexec --boot-size 2GiB --root-size rest
''' + parser + '''
cp_validate
echo "$use_kexec:$part_boot_size:$part_root_size"
''', '1:2GiB:rest')
        self.ok('''
set -- ubuntu 24.04 --root-size 300GiB --boot-size 2GiB --efi-size 512MiB --data-size rest --data-mount /srv/data
''' + parser + '''
cp_validate
echo "$custom_partition:$part_root_size:$part_boot_size:$part_efi_size:$part_data_size:$part_data_mount"
''', '1:300GiB:2GiB:512MiB:rest:/srv/data')

    @unittest.skipIf('ash' in SHELL, 'Entry CLI uses Bash')
    def test_paired_cli_normalization_and_legacy_compatibility(self):
        parser = self.entry_parser()
        for args in [
            'ubuntu 24.04 --root-size 8GiB --data-size rest /data --data-size 2GiB /home --data-size 3GiB /opt',
            '--data-size=rest /data --data-size 2GiB /home --root-size 8GiB --data-size=3GiB /opt ubuntu 24.04',
        ]:
            self.ok('set -- ' + args + '\n' + parser + '''
cp_plan 32768 bios 2048
echo "$part_data_specs:$p_data_count"
''', 'rest:/data,2GiB:/home,3GiB:/opt:3')
        self.ok('''set -- ubuntu 24.04 --root-size 8GiB --sleep 2 --password '--data-size' --data-size rest --data-mount /home
assert_username_valid() { :; }
''' + parser + '''
cp_validate
echo "$password:$p_data_count:$part_data_mount:$hold"
''', '--data-size:1:/home:2')
        for args in ['--data-size 2GiB /home,3GiB:/opt',
                     '--data-size 2GiB:/home,3GiB /opt',
                     '--data-size 2GiB /home --data-mount /opt',
                     '--data-size 2GiB --data-size 3GiB',
                     '--data-mount /home --data-size 2GiB /opt']:
            self.bad('error_and_exit() { echo "$*" >&2; exit 9; }; set -- ubuntu 24.04 ' + args + '\n' + parser)

    @unittest.skipIf('ash' in SHELL, 'Entry CLI uses Bash')
    def test_custom_flags_remain_ubuntu_only(self):
        self.bad('set -- debian 24.04 --root-size 8GiB\n' + self.entry_parser(),
                 'root-size')

    def test_fstab_idempotence_and_grub(self):
        self.ok('''
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/etc"
printf '# keep comment\nLABEL=old / ext4 defaults 0 1\nLABEL=oldboot /boot ext4 defaults 0 2\nLABEL=oldesp /boot/efi vfat defaults 0 0\n/swapfile none swap sw 0 0\n' >"$tmp/etc/fstab"
dev_os=/dev/vda3 dev_boot=/dev/vda2 dev_efi=/dev/vda1 dev_data=/dev/vda4 part_data_mount=/data
lsblk() { case "$*" in *vda1) echo EFI_UUID;; *vda2) echo BOOT_UUID;; *vda3) echo ROOT_UUID;; *vda4) echo DATA_UUID;; esac; }
cp_write_fstab "$tmp"
cp_write_fstab "$tmp"
[ "$(grep -c ' /boot ' "$tmp/etc/fstab")" = 1 ]
grep -q '^UUID=ROOT_UUID / ext4 defaults 0 1$' "$tmp/etc/fstab"
grep -q '^UUID=DATA_UUID /data ext4 defaults 0 2$' "$tmp/etc/fstab"
grep -q '^# keep comment$' "$tmp/etc/fstab"
grep -q '^/swapfile' "$tmp/etc/fstab"
! grep -q 'LABEL=old' "$tmp/etc/fstab"
cp_fix_efi_grub "$tmp"
grep -q -- '--set=root BOOT_UUID' "$tmp/boot/efi/EFI/ubuntu/grub.cfg"
grep -Fq 'set prefix=($root)/grub' "$tmp/boot/efi/EFI/ubuntu/grub.cfg"
dev_boot=
cp_fix_efi_grub "$tmp"
grep -q -- '--set=root ROOT_UUID' "$tmp/boot/efi/EFI/ubuntu/grub.cfg"
grep -Fq 'set prefix=($root)/boot/grub' "$tmp/boot/efi/EFI/ubuntu/grub.cfg"
''')

    @unittest.skipIf('ash' in SHELL, 'Entry cmdline builder uses Bash')
    def test_entrypoint_cmdline(self):
        fn = ENTRY.split('build_extra_cmdline() {', 1)[1].split('\necho_tmp_ttys()', 1)[0]
        self.ok('''
is_need_quote() { return 1; }
is_grub_dir_linked() { return 1; }
custom_partition=1 part_root_size=300GiB part_data_specs=2GiB:/home,rest:/opt
build_extra_cmdline() {''' + fn + '''
build_extra_cmdline
case "$extra_cmdline" in *"extra_custom_partition=1"*"extra_part_root_size=300GiB"*"extra_part_data_specs=2GiB:/home,rest:/opt"*) :;; *) exit 1;; esac
''')


if __name__ == '__main__':
    unittest.main(verbosity=2)
