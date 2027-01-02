#!/bin/sh
# Native two-member Linux MD. Shared by the Bash frontend and Alpine ash.
# shellcheck disable=SC2154,SC2034

raid_options() {
    case "$raid_level" in
        0|1) [ -z "$target_given" ] && [ -n "$raid_disks" ] || return 1 ;;
        same) [ -z "$target_given" ] && [ "$raid_rebuild" = 1 ] || return 1 ;;
        none) [ -n "$target_given" ] && [ -n "$raid_disks" ] && [ "$raid_rebuild" = 1 ] || return 1 ;;
        *) return 1 ;;
    esac
    [ -z "$confirm_disk" ] || return 1
    case "$raid_disks" in
        '') [ "$raid_level" = same ] ;;
        ,*|*,|*,*,*) return 1 ;;
        *,*) [ "${raid_disks%,*}" != "${raid_disks#*,}" ] ;;
        *) return 1 ;;
    esac
}

raid_disk() {
    local dev
    dev=$(readlink -f "/dev/${1#/dev/}") || return 1
    printf '%s\n' "$rd_inventory" | grep -Fxq -- "${dev#/dev/}" || return 1
    printf '%s\n' "${dev#/dev/}"
}

raid_part() {
    case "$1" in
        *[0-9]) echo "/dev/${1}p$2" ;;
        *) echo "/dev/$1$2" ;;
    esac
}

# One line per MD member. Compare identities, slots and physical offsets, never
# transient /dev/md numbers or counters that advance during a clean shutdown.
raid_scan() {
    local disk dir node types holder info uuid role metadata level members state num slot
    for disk in "$xda" "$rdb"; do
        [ "$disk" = "$xda" ] && slot=A || slot=B
        for dir in "/sys/block/$disk" "/sys/block/$disk"/*; do
            num=0
            if [ "$dir" != "/sys/block/$disk" ]; then
                [ -f "$dir/partition" ] || continue
                num=$(cat "$dir/partition") || return 1
            fi
            node=/dev/${dir##*/}
            [ -b "$node" ] || return 1
            types=$(wipefs --no-act --noheadings --output TYPE "$node") || return 1
            holder=$(ls -A "$dir/holders") || return 1
            if ! printf '%s\n' "$types" | grep -qw linux_raid_member; then
                dg_check_signature "$node" "$types" || return 1
                [ -z "$holder" ] || { dg_fail "Active holder on $node"; return 1; }
                continue
            fi
            [ "$raid_rebuild" = 1 ] || { dg_fail "Existing MD member $node requires --rebuild-raid"; return 1; }
            dg_check_signature "$node" "$(echo "$types" | sed 's/linux_raid_member//g')" || return 1
            info=$(LC_ALL=C mdadm --examine "$node") || return 1
            uuid=$(echo "$info" | awk '/Array UUID :/{print $4}')
            level=$(echo "$info" | awk '/Raid Level :/{print $4}')
            members=$(echo "$info" | awk '/Raid Devices :/{print $4}')
            role=$(echo "$info" | awk '/Device Role : Active device/{print $6}')
            metadata=$(echo "$info" | awk '/Version :/{print $3; exit}')
            state=$(echo "$info" | awk '/Array State :/{print $4}')
            case "$level:$members:$role:$state:$metadata" in
                raid[01]:2:[01]:AA:1.[012]) ;;
                *) dg_fail "Unsupported or incomplete MD on $node ($level $members $role $state $metadata)"; return 1 ;;
            esac
            [ "${#uuid}" = 35 ] || return 1
            if [ -n "$holder" ]; then
                raid_check_active "$holder" "$uuid" || return 1
            elif [ "${rd_live:-0}" != 1 ]; then
                dg_fail "Inactive member $node: assemble and check array first"; return 1
            fi
            printf '%s %s %s %s %s %s %s %s\n' "$slot" "$num" "$uuid" "$level" "$role" "$metadata" \
                "$(cat "$dir/size")" "$(cat "$dir/start" 2>/dev/null || echo 0)"
        done
    done
}

raid_check_active() {
    local sys=/sys/block/$1 uuid
    [ -d "$sys/md" ] && [ -z "$(ls -A "$sys/holders")" ] || return 1
    [ "$(cat "$sys/md/raid_disks")" = 2 ] || return 1
    [ ! -e "$sys/md/degraded" ] || [ "$(cat "$sys/md/degraded")" = 0 ] || return 1
    [ ! -e "$sys/md/sync_action" ] || [ "$(cat "$sys/md/sync_action")" = idle ] || return 1
    uuid=$(mdadm --detail --export "/dev/$1" | sed -n 's/^MD_UUID=//p')
    [ "$uuid" = "$2" ] || return 1
    local slave parent types
    for slave in "$sys"/slaves/*; do
        parent=$(lsblk -dnro PKNAME "/dev/${slave##*/}") || return 1
        case "${parent:-${slave##*/}}" in "$xda"|"$rdb") ;; *) return 1 ;; esac
    done
    types=$(wipefs --no-act --noheadings --output TYPE "/dev/$1") || return 1
    dg_check_signature "/dev/$1" "$types"
}

raid_pairs() {
    awk 'NF {
        if(NF!=8 || ++slots[$3,$1]>1 || ++roles[$3,$5]>1) exit 1
        key=$4 ":" $6
        if(n[$3]++ && kind[$3]!=key) exit 1
        kind[$3]=key
    } END {for(i in n) if(n[i]!=2 || !slots[i,"A"] || !slots[i,"B"]) exit 1}'
}

raid_snapshot() {
    local rows
    rows=$(raid_scan) || return 1
    printf '%s\n' "$rows" | raid_pairs || { dg_fail 'Each array must have both members on the selected disks'; return 1; }
    printf '%s\n' "$rows" | LC_ALL=C sort
}

raid_resolve() {
    local dg_id dg_hash a b
    dg_id=$rd_id1 dg_hash=$rd_fp1
    a=$(dg_resolve identity) || return 1
    dg_id=$rd_id2 dg_hash=$rd_fp2
    b=$(dg_resolve identity) || return 1
    [ "$a" != "$b" ] || return 1
    xda=$a rdb=$b
    [ "$(cat "/sys/block/$a/queue/logical_block_size")" = "$(cat "/sys/block/$b/queue/logical_block_size")" ] || return 1
}

raid_preflight() {
    local src md parents="" first second tmp
    raid_options || { dg_fail 'Use --raid 0|1|same|none with two disks. same/none require --rebuild-raid. Only none takes --target-disk.'; return 1; }
    command -v mdadm >/dev/null || { dg_fail 'Install mdadm before using --raid'; return 1; }
    rd_inventory=$(dg_disks) || return 1
    dg_count=$(echo "$rd_inventory" | wc -l)
    lsblk -e 2 -o NAME,TYPE,SIZE,MODEL,SERIAL,WWN,PTUUID || return 1
    if [ "$raid_level" = same ]; then
        src=$(findmnt -nro SOURCE /) || return 1
        md=$(lsblk -dnro KNAME "$src") || return 1
        case "$(cat "/sys/block/$md/md/level")" in
            raid0) raid_level=0 ;;
            raid1) raid_level=1 ;;
            *) dg_fail 'same requires a direct MD RAID0/1 root'; return 1 ;;
        esac
        parents=$(lsblk -snro NAME,TYPE "$src" | awk '$2=="disk"{print $1}' | sort -u)
        [ "$(echo "$parents" | wc -l)" = 2 ] || return 1
        if [ -z "$raid_disks" ]; then raid_disks=$(echo "$parents" | paste -sd,); fi
    fi
    first=$(raid_disk "${raid_disks%,*}") || return 1
    second=$(raid_disk "${raid_disks#*,}") || return 1
    if [ -n "$parents" ]; then
        [ "$(printf '%s\n' "$first" "$second" | sort)" = "$parents" ] || return 1
    fi
    if [ "$raid_level" = none ]; then
        tmp=$(raid_disk "$xda") || return 1
        if [ "$tmp" = "$second" ]; then second=$first; first=$tmp; fi
        [ "$tmp" = "$first" ] || return 1
    fi
    rd_id1=$(dg_ptuuid "$first") || return 1
    rd_fp1=$(dg_fingerprint "$first" "$rd_id1") || return 1
    rd_id2=$(dg_ptuuid "$second") || return 1
    rd_fp2=$(dg_fingerprint "$second" "$rd_id2") || return 1
    raid_resolve || return 1
    [ "$xda" = "$first" ] && [ "$rdb" = "$second" ] || return 1
    rd_old=$(raid_snapshot) || return 1
    if [ "$raid_level" = none ] && [ -z "$rd_old" ]; then dg_fail 'No array to remove'; return 1; fi
    echo "ERASE BOTH /dev/$xda /dev/$rdb. Existing MD members (A/B, partition, UUID, level, slot, metadata, sectors, start):"
    printf '%s\n' "${rd_old:-none}"
    raid_plan || return 1
    main_disk=${rd_id1:-blank} disk_guard=1 custom_partition=1
    dg_id=$rd_id1 dg_hash=$rd_fp1
    if [ "$disk_preview" = 1 ]; then echo 'DRY RUN: no installation prepared'; fi
}

raid_save() {
    printf '%s:%s:%s:%s\n' "$raid_level" "${raid_rebuild:-0}" "$rd_id2" "$rd_fp2" >"$1/raid.identity"
    printf '%s\n' "$rd_old" >"$1/raid.members"
}

raid_recheck() {
    local rows
    raid_resolve || return 1
    rows=$(raid_snapshot) || return 1
    [ "$rows" = "$rd_old" ] || { dg_fail 'RAID membership changed'; return 1; }
    echo "Disk safety: verified pair /dev/$xda /dev/$rdb"
}

raid_restore() {
    local lvl
    IFS=: read -r dg_count rd_id1 rd_fp1 < /configs/disk.identity || return 1
    IFS=: read -r lvl raid_rebuild rd_id2 rd_fp2 < /configs/raid.identity || return 1
    [ "$lvl" = "$raid_level" ] && [ "${rd_id1:-blank}" = "$main_disk" ] || return 1
    rd_old=$(cat /configs/raid.members) || return 1
    rd_live=1
    raid_recheck
}

# Stage the cloud image in RAM before stopping any array. Per-member MiB
# boundaries include 1 MiB for native 1.2 metadata and explicit data offset.
raid_plan() {
    local a b cap pos end n item point size rest root step heads
    cp_validate || return 1
    [ "$p_boot" -gt 0 ] || { dg_fail 'RAID requires separate /boot'; return 1; }
    a=$(blockdev --getsize64 "/dev/$xda") || return 1
    b=$(blockdev --getsize64 "/dev/$rdb") || return 1
    if [ "$raid_level" != none ] && [ "$b" -lt "$a" ]; then a=$b; fi
    cap=$((a / 1048576 - 1))
    pos=2
    if is_efi; then pos=$((1 + p_efi)); fi
    rd_start=$pos
    case "$raid_level" in
        none) step=1 heads=0 ;;
        0) step=2 heads=1 ;;
        1) step=1 heads=1 ;;
        *) return 1 ;;
    esac
    rd_plan=''
    # RAID0 uses 512 KiB chunks, so odd MiB logical sizes are exact.
    pos=$((pos * 2))
    end=$((pos + (p_boot + heads) * 2))
    rd_plan="2 /boot $pos $end $p_boot"
    pos=$end
    root=$p_root
    if [ "$root" = rest ]; then
        root=$((((cap * 2 - pos) / 2 - (p_data_count + 1) * heads) * step - p_data_fixed))
    fi
    [ "$root" -ge 8192 ] || { dg_fail 'Less than 8GiB for root'; return 1; }
    n=3
    rest="$root:/${p_data_specs:+,$p_data_specs}"
    while [ -n "$rest" ]; do
        item=${rest%%,*} size=${item%%:*} point=${item#*:}
        case "$rest" in *,*) rest=${rest#*,} ;; *) rest='' ;; esac
        if [ "$size" = rest ]; then size=$(((cap * 2 - pos - heads * 2) * step / 2)); fi
        end=$((pos + heads * 2 + size * 2 / step))
        [ "$size" -ge 1024 ] && [ "$end" -le "$((cap * 2))" ] && [ "$n" -le 128 ] || {
            dg_fail 'Insufficient RAID capacity or too many partitions'; return 1;
        }
        rd_plan="$rd_plan
$n $point $pos $end $size"
        pos=$end n=$((n + 1))
    done
    case "$raid_level" in
        none) echo "Single disk /dev/$xda. /dev/$rdb will be cleared." ;;
        *) echo "RAID$raid_level root and data, RAID1 /boot" ;;
    esac
    echo "$rd_plan" | awk '{print $2, $5 " MiB"}'
}

raid_release() {
    local disk node slot num uuid rest md active='' dev
    # No global mdadm --stop --scan, swapoff -a or dmsetup remove_all.
    raid_recheck || error_and_exit 'Disk/array check failed before wipe'
    mkdir /run/reinstall-raid-started || error_and_exit 'Refusing repeated destructive stage'
    if [ -n "$rd_old" ]; then
        while read -r slot num uuid rest; do
            [ "$slot" = A ] && disk=$xda || disk=$rdb
            node=/dev/$disk
            if [ "$num" != 0 ]; then node=$(raid_part "$disk" "$num"); fi
            md=$(ls -A "/sys/class/block/${node##*/}/holders")
            if [ -n "$md" ]; then
                raid_check_active "$md" "$uuid" || error_and_exit 'Unexpected holder'
                case " $active " in *" $md "*) ;; *) active="$active $md" ;; esac
            fi
        done <<EOF
$rd_old
EOF
        for md in $active; do mdadm --stop "/dev/$md"; done
    fi
    raid_recheck || error_and_exit 'Disk/array changed during stop'
    for disk in "$xda" "$rdb"; do
        for dev in "/sys/block/$disk" "/sys/block/$disk"/*; do
            [ "$dev" = "/sys/block/$disk" ] || [ -f "$dev/partition" ] || continue
            [ -z "$(ls -A "$dev/holders")" ] || error_and_exit 'Device still in use'
            if findmnt -rn -S "/dev/${dev##*/}" >/dev/null; then error_and_exit 'Target mounted'; fi
        done
    done
    for disk in "$xda" "$rdb"; do
        echo "Disk safety: verified /dev/$disk before wipe"
        for dev in "/sys/block/$disk"/*; do
            [ -f "$dev/partition" ] || continue
            wipefs -af "/dev/${dev##*/}"
        done
        wipefs -af "/dev/$disk"
    done
}

raid_create() {
    local disk disks n point start end size level a b dev idx=110 opts label
    disks=$xda
    if [ "$raid_level" != none ]; then disks="$xda $rdb"; fi
    raid_plan || error_and_exit 'Invalid RAID layout'
    raid_release
    dev_efi='' dev_boot='' dev_os='' rd_data='' rd_arrays=''
    for disk in $disks; do
        parted -s "/dev/$disk" mklabel gpt
        if is_efi; then
            parted -s "/dev/$disk" mkpart EFI fat32 1MiB "${rd_start}MiB" set 1 esp on
        else
            parted -s "/dev/$disk" mkpart BIOS-GRUB 1MiB 2MiB set 1 bios_grub on
        fi
        while read -r n point start end size; do
            parted -s "/dev/$disk" mkpart "part$n" ext4 "$((start * 512))KiB" "$((end * 512))KiB"
            if [ "$raid_level" != none ]; then parted -s "/dev/$disk" set "$n" raid on; fi
        done <<EOF
$rd_plan
EOF
        partprobe "/dev/$disk"
    done
    update_part
    for disk in $disks; do
        dev=$(raid_part "$disk" 1)
        if is_efi; then mkfs.fat -F 32 "$dev"; else fill_zero "$dev"; fi
    done
    if is_efi; then dev_efi=$(raid_part "$xda" 1); fi
    while read -r n point start end size; do
        a=$(raid_part "$xda" "$n")
        b=$(raid_part "$rdb" "$n")
        dev=$a
        if [ "$raid_level" != none ]; then
            level=$raid_level
            if [ "$n" = 2 ]; then level=1; fi
            while [ -e "/dev/md$idx" ] || [ -d "/sys/block/md$idx" ]; do idx=$((idx + 1)); done
            dev=/dev/md$idx
            idx=$((idx + 1))
            if [ "$level" = 1 ]; then opts="--bitmap=none --size=$((size * 1024))"; else opts='--chunk=512'; fi
            wipefs -af "$a" "$b"
            # shellcheck disable=SC2086
            mdadm --create "$dev" --run --level="$level" --raid-devices=2 \
                --metadata=1.2 --data-offset=1M --homehost=any --name="reinstall$n" $opts "$a" "$b"
            rd_arrays="$rd_arrays $dev"
        fi
        [ "$(blockdev --getsize64 "$dev")" = "$((size * 1048576))" ] || error_and_exit "Incorrect MD size $dev"
        case "$n" in
            2) dev_boot=$dev ;;
            3) dev_os=$dev ;;
            *) label=DATA$n
               mkfs.ext4 -F -L "$label" "$dev"
               rd_data="${rd_data:+$rd_data
}$dev:$point" ;;
        esac
    done <<EOF
$rd_plan
EOF
}

raid_prepare_os() {
    local os_dir=$1 dev uuid
    chroot_apt_install "$os_dir" mdadm
    mkdir -p "$os_dir/etc/mdadm"
    {
        echo 'HOMEHOST <system>'
        echo 'MAILADDR root'
        for dev in $rd_arrays; do
            uuid=$(mdadm --detail --export "$dev" | sed -n 's/^MD_UUID=//p')
            [ "${#uuid}" = 35 ] || error_and_exit "No MD UUID for $dev"
            echo "ARRAY $dev UUID=$uuid"
        done
        echo 'AUTO -all'
    } >"$os_dir/etc/mdadm/mdadm.conf"
    echo 'BOOT_DEGRADED=true' >"$os_dir/etc/initramfs-tools/conf.d/mdadm"
    printf 'md_mod\nraid1\nraid0\n' >>"$os_dir/etc/initramfs-tools/modules"
    echo 'GRUB_PRELOAD_MODULES="part_gpt diskfilter mdraid1x"' >"$os_dir/etc/default/grub.d/91-reinstall-md.cfg"
    sed -i '/^GRUB_FORCE_PARTUUID=/d' "$os_dir/etc/default/grub.d/"*.cfg
    if ! is_efi; then
        echo "grub-pc grub-pc/install_devices multiselect /dev/$xda, /dev/$rdb" | chroot "$os_dir" debconf-set-selections
        chroot "$os_dir" grub-install "/dev/$rdb"
    fi
}

raid_finish_os() {
    local second uuid
    chroot /os update-initramfs -u -k all
    if is_efi; then
        second=$(raid_part "$rdb" 1)
        uuid=$(blkid -s UUID -o value "$second")
        [ -n "$uuid" ] && [ "$uuid" != "$(blkid -s UUID -o value "$dev_efi")" ] || error_and_exit 'Invalid ESP UUID'
        sed -i '/ \/boot\/efi /s/umask=0077/umask=0077,nofail,x-systemd.device-timeout=5s/' /os/etc/fstab
        mkdir -p /os/boot/efi2
        echo "UUID=$uuid /boot/efi2 vfat umask=0077,nofail,x-systemd.device-timeout=5s 0 2" >>/os/etc/fstab
        mount "$second" /os/boot/efi2
        cat >/os/usr/local/sbin/reinstall-sync-esp <<'EOF'
#!/bin/sh
set -eu
mountpoint -q /boot/efi && mountpoint -q /boot/efi2 || exit 0
test -s /boot/efi/EFI/ubuntu/grub.cfg
test -s /boot/efi/EFI/BOOT/BOOTX64.EFI
cp -R /boot/efi/EFI /boot/efi2/
sync
EOF
        chmod 755 /os/usr/local/sbin/reinstall-sync-esp
        echo 'DPkg::Post-Invoke { "/usr/local/sbin/reinstall-sync-esp"; };' >/os/etc/apt/apt.conf.d/99-reinstall-esp
        chroot /os /usr/local/sbin/reinstall-sync-esp
        test -s /os/boot/efi2/EFI/BOOT/BOOTX64.EFI
    fi
}
