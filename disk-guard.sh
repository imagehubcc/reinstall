#!/bin/sh
# Linux host and Alpine installer. Keep disk names out of the identity record.
dg_fail() {
    echo "Disk safety: $*" >&2
    return 1
}

dg_disks() {
    local rows
    rows=$(lsblk -e 2 -dnro NAME,TYPE) || return 1
    printf '%s\n' "$rows" | awk '$2=="disk" && $1 !~ /^(nbd|loop|zram|ram)[0-9]+$/ {print $1}'
}

dg_ptuuid() {
    local probe rc
    probe=$(blkid -p -o export "/dev/$1") || {
        rc=$?
        [ "$rc" = 2 ] || return 1
    }
    printf '%s\n' "$probe" | sed -n 's/^PTUUID=//p' | tr 'A-F' 'a-f'
}

# Read sysfs directly. Alpine may not have udev's SERIAL/WWN database.
dg_fingerprint() {
    dg_fingerprint_dir "/sys/block/$1" "$2"
}

dg_fingerprint_dir() {
    local dir=$1 key value ids='' model='' size digest
    size=$(cat "$dir/size") || return 1
    [ "$size" -gt 0 ] || return 1
    for key in wwid device/wwid serial device/serial device/vpd_pg80 device/model; do
        [ -f "$dir/$key" ] || continue
        # Some SCSI drivers expose device/serial but return ENXIO on read.
        # Treat that as absent only with another ID. A previously readable
        # serial disappearing still changes the fingerprint and blocks wiping.
        if ! value=$(sha256sum 2>/dev/null <"$dir/$key"); then
            if [ "$key" = device/serial ] && [ -n "$ids" ]; then continue; fi
            dg_fail "Cannot read $dir/$key"
            return 1
        fi
        case "$key" in
            device/model) model=${value%% *} ;;
            *) ids="$ids|$key=${value%% *}" ;;
        esac
    done
    [ -n "$ids" ] || [ -n "$2" ] || { dg_fail "No PTUUID or hardware ID for $dir"; return 1; }
    digest=$(printf '%s' "$size:$ids:$model" | sha256sum) || return 1
    printf '%s\n' "${digest%% *}"
}

dg_check_signature() {
    case "$2" in
        *raid*|*RAID*|*LVM*|*zfs*|*btrfs*|*crypto_LUKS*|*bcache*)
            dg_fail "Protected member or volume: $1 ($2)"; return 1 ;;
    esac
}

dg_check_members() {
    local node types dir root=/sys/block/$1
    for dir in "$root" "$root"/*; do
        [ "$dir" = "$root" ] || [ -f "$dir/partition" ] || continue
        node=/dev/${dir##*/}
        [ -b "$node" ] || return 1
        types=$(wipefs --no-act --noheadings --output TYPE "$node") || return 1
        dg_check_signature "$node" "$types" || return 1
        types=$(ls -A "$dir/holders") || return 1
        [ -z "$types" ] || { dg_fail "Active block holders on $node"; return 1; }
    done
}

dg_writable() {
    [ "$(cat "/sys/block/$1/ro")" = 0 ]
}

# Require one and only one matching PTUUID, including after device renumbering.
# Without a partition table require a unique hardware fingerprint.
dg_resolve() {
    local disks disk pt fp match='' count=0
    disks=$(dg_disks) || return 1
    for disk in $disks; do
        count=$((count + 1))
        pt=$(dg_ptuuid "$disk") || return 1
        [ "$pt" = "$dg_id" ] || continue
        if [ -z "$pt" ]; then
            fp=$(dg_fingerprint "$disk" "$pt") || return 1
            [ "$fp" = "$dg_hash" ] || continue
        fi
        [ -z "$match" ] || { dg_fail 'Ambiguous disk identity (duplicate PTUUID or fingerprint)'; return 1; }
        match=$disk
    done
    [ "$count" = "$dg_count" ] || { dg_fail 'Disk count changed'; return 1; }
    [ -n "$match" ] || { dg_fail 'Target missing'; return 1; }
    fp=$(dg_fingerprint "$match" "$dg_id") || return 1
    [ "$fp" = "$dg_hash" ] || { dg_fail 'Hardware identity or size changed'; return 1; }
    dg_writable "$match" || { dg_fail 'Read-only disk'; return 1; }
    if [ "${1:-}" != identity ]; then dg_check_members "$match" || return 1; fi
    printf '%s\n' "$match"
}

dg_before_wipe() {
    [ "${disk_guard:-0}" = 1 ] || return 0
    local actual
    actual=$(dg_resolve) || return 1
    [ "$actual" = "$xda" ] || { dg_fail 'Target changed before wipe'; return 1; }
    echo "Disk safety: verified /dev/$actual before wipe"
}

dg_restore() {
    IFS=: read -r dg_count dg_id dg_hash < /configs/disk.identity || return 1
    [ -n "$dg_hash" ] && [ "${dg_id:-blank}" = "$main_disk" ] || return 1
    xda=$(dg_resolve) || return 1
    echo "Disk safety: identified /dev/$xda"
}

dg_confirm() {
    local answer
    if [ -n "${confirm_disk:-}" ]; then
        [ -n "${target_given:-}" ] && [ "${confirm_disk#/dev/}" = "$xda" ] ||
            { dg_fail '--confirm-disk must match the explicit target device name'; return 1; }
    elif [ "$dg_count" -gt 1 ] || [ "${cross_disk:-0}" = 1 ]; then
        printf 'ERASE /dev/%s. Type %s to confirm: ' "$xda" "$xda" >&2
        IFS= read -r answer && [ "$answer" = "$xda" ] || { dg_fail 'Erase not confirmed'; return 1; }
    fi
}

dg_preflight() {
    local disks roots='' source match mode bytes dev
    disks=$(dg_disks) || return 1
    [ -n "$disks" ] || return 1
    dg_count=$(printf '%s\n' "$disks" | wc -l)
    lsblk -e 2 -d -o NAME,TYPE,SIZE,MODEL,SERIAL,WWN,PTUUID || return 1
    if ! is_in_liveos; then
        source=$(findmnt -nro SOURCE /) || return 1
        roots=$(lsblk -snro NAME,TYPE "${source%%\[*}" | awk '$2=="disk" {print $1}' | sort -u)
        echo "Root disk(s): $roots"
    fi
    if is_in_liveos && [ -z "${target_given:-}" ] && [ "${disk_preview:-0}" != 1 ]; then
        # shellcheck disable=SC2086
        select_xda_from_list $disks || return 1
    elif [ -z "${target_given:-}" ]; then
        if [ -z "$roots" ] || [ "$(printf '%s\n' "$roots" | wc -l)" -ne 1 ]; then
            dg_fail 'Specify one whole disk with --target-disk'; return 1
        fi
        xda=$roots
    else
        dev=$(readlink -f "/dev/$xda") || return 1
        xda=${dev#/dev/}
    fi
    printf '%s\n' "$disks" | grep -Fxq -- "$xda" || { dg_fail 'Target must be a whole disk'; return 1; }
    echo "ERASE target: /dev/$xda"
    dg_check_members "$xda" || return 1
    dg_id=$(dg_ptuuid "$xda") || return 1
    dg_hash=$(dg_fingerprint "$xda" "$dg_id") || return 1
    match=$(dg_resolve) || return 1
    [ "$match" = "$xda" ] || return 1
    main_disk=${dg_id:-blank}
    mode=bios
    if is_efi; then mode=efi; fi
    if [ "$roots" != "$xda" ]; then
        cross_disk=1
        echo 'Other disk: check firmware boot order and console access. BIOS may still boot the original disk.' >&2
    fi
    if [ "${custom_partition:-0}" = 1 ]; then
        bytes=$(blockdev --getsize64 "/dev/$xda") || return 1
        echo 'Estimate only: 2 GiB temporary installer, recalculated during installation.'
        cp_plan "$((bytes / 1048576))" "$mode" 2048 || return 1
        cp_show_plan
    else
        echo "Ubuntu default layout ($mode): system and boot partitions on /dev/$xda"
    fi
    if [ "${disk_preview:-0}" = 1 ]; then
        if [ -n "${confirm_disk:-}" ]; then dg_confirm || return 1; fi
        echo 'DRY RUN: no installation prepared'
        return 0
    fi
    dg_confirm || return 1
    disk_guard=1
}
