#!/bin/bash
# Build the SWEET iOS root: one case-sensitive HFS+ image holding an iOS OS
# root filesystem plus its cryptexes, for the userdata partition (rd=ufsroot0).
#
#   mkiosroot.sh OS.dmg SYSTEMOS.dmg APPOS.dmg OUT.img [SIZE]     (SIZE default 16G)
#
# The IPSW images are raw APFS with LZBITMAP-compressed files: they are read
# through apfs-fuse (decompressing), so the HFS+ copy is uncompressed. On a
# device /private/preboot is its own volume holding the cryptexes, which
# /System/Cryptexes/{OS,App} link to; here they live inside the one volume.
# Owners, modes, symlinks and hard links are preserved (rsync -aH as root).
#
# The volume is journaled (XNU replays the journal after a panic; Linux only
# mounts it read-write with -o force and leaves the journal empty). SWEET
# additions: /System/Library/Caches/com.apple.dyld hard-links the SystemOS
# cryptex shared cache (ignition_level=1 looks there), and
# /private/var/keybags/systembag.kb is the plain-plist system keybag that
# keybagd reads with /defaults/no-effaceable-storage (tools/mkadt.py).
set -euo pipefail

[[ $# -ge 4 ]] || { sed -n '2,12p' "$0"; exit 2; }
script_dir=$(cd "$(dirname "$0")" && pwd)
os=$(realpath "$1") sysos=$(realpath "$2") appos=$(realpath "$3") out=$4
default_size=16G
if [[ "$os" == *.aea || "$sysos" == *.aea || "$appos" == *.aea ]]; then
	default_size=28G
fi
size=${5:-$default_size}
[[ ! -e $out ]] || { echo "refusing to overwrite $out" >&2; exit 1; }

# Pre-flight tool check
missing_tools=()
for tool in apfs-fuse mkfs.hfsplus rsync; do
	command -v "$tool" >/dev/null 2>&1 || missing_tools+=("$tool")
done
if [[ "$os" == *.aea || "$sysos" == *.aea || "$appos" == *.aea ]]; then
	if ! command -v ipsw >/dev/null 2>&1 && ! command -v aea >/dev/null 2>&1; then
		missing_tools+=("ipsw (for .dmg.aea decryption)")
	fi
fi

if [[ ${#missing_tools[@]} -gt 0 ]]; then
	echo "Error: missing required host utilities: ${missing_tools[*]}" >&2
	echo "  Install instructions:" >&2
	echo "    Arch Linux:    sudo pacman -S apfs-fuse hfsprogs rsync" >&2
	echo "    Ubuntu/Debian: sudo apt install apfs-fuse hfsprogs rsync" >&2
	echo "    Fedora:        sudo dnf install apfs-fuse hfsplus-tools rsync" >&2
	exit 1
fi

work=$(mktemp -d)
mounts=()
cleanup() {
	local busy=0
	for m in "${mounts[@]}"; do
		if mountpoint -q "$m"; then
			sudo umount "$m" 2>/dev/null || true
		fi
		mountpoint -q "$m" && busy=1
	done
	# Never recurse into a directory that is still mounted (the root is writable).
	if [[ $busy == 0 ]]; then
		rm -f "$work"/*.dmg
		rmdir "$work"/* "$work" 2>/dev/null || true
	else
		echo "still mounted under $work: left in place" >&2
	fi
}
trap cleanup EXIT

decrypt_if_aea() {
	local src=$1
	if [[ "$src" != *.aea ]]; then
		printf '%s\n' "$src"
		return
	fi
	local dst=${src%.aea}
	if [[ -f "$dst" ]]; then
		echo "reusing decrypted $dst" >&2
		printf '%s\n' "$dst"
		return
	fi
	echo "decrypting $src -> $dst ..." >&2
	if command -v ipsw >/dev/null 2>&1; then
		ipsw fw aea "$src" -o "$(dirname "$dst")" >&2
	else
		echo "error: ipsw is required to decrypt $src" >&2
		exit 1
	fi
	[[ -f "$dst" ]] || { echo "error: expected decrypted DMG at $dst" >&2; exit 1; }
	printf '%s\n' "$dst"
}

# apfs-fuse splits its options on ',' (e.g. in iPhone10,3 paths): use links.
# Keep the .dmg name: apfs-fuse only parses UDIF images (the OS one is UDIF,
# the cryptexes are raw APFS) when the file name ends in .dmg.
apfs_mount() {
	local img
	img=$(decrypt_if_aea "$1")
	ln -s "$img" "$work/$2.dmg"
	mkdir "$work/$2"
	# As root: a user's FUSE mount is unreadable to the root rsync below.
	sudo "$(command -v apfs-fuse)" "$work/$2.dmg" "$work/$2"
	mounts+=("$work/$2")
}
apfs_mount "$os" os
apfs_mount "$sysos" sysos
apfs_mount "$appos" appos

truncate -s "$size" "$out"
mkfs.hfsplus -s -v iOSRoot "$out"
mkdir "$work/root"
sudo mount -t hfsplus -o loop,force "$out" "$work/root"
mounts=("$work/root" "${mounts[@]}")

copy() {
	echo "copying $1 -> ${2#"$work/root"}"
	sudo mkdir -p "$2"
	sudo rsync -aH --numeric-ids "$1/" "$2/"
}
copy "$work/os/root" "$work/root"
copy "$work/sysos/root" "$work/root/private/preboot/Cryptexes/OS"
copy "$work/appos/root" "$work/root/private/preboot/Cryptexes/App"

# Shared cache where dyld looks at ignition level 1: hard links, no extra space.
dsc=private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld
sudo mkdir -p "$work/root/System/Library/Caches/com.apple.dyld"
for f in "$work/root/$dsc"/*; do
	sudo ln "$f" "$work/root/System/Library/Caches/com.apple.dyld/${f##*/}"
done

# dyld does not search the cryptexes at ignition level 1: hard-link every
# cryptex file that has no counterpart in the OS root (libobjc-trampolines,
# libffi-trampolines, libstdc++, ...) to its root path.
for c in OS App; do
	(cd "$work/root/private/preboot/Cryptexes/$c" && sudo find . ! -type d ! -path './System/Library/Caches/com.apple.dyld/*') |
	while IFS= read -r f; do
		f=${f#./}
		if ! sudo test -e "$work/root/$f" && ! sudo test -L "$work/root/$f"; then
			sudo mkdir -p "$work/root/$(dirname "$f")"
			src="$work/root/private/preboot/Cryptexes/$c/$f"
			# Linux hfsplus cannot hard-link symlinks: copy those.
			if sudo test -L "$src"; then sudo cp -P "$src" "$work/root/$f"; else sudo ln "$src" "$work/root/$f"; fi
			echo "linked $c:/$f"
		fi
	done
done

# logd's log stores, normally made at restore: it checks owner _logd (272)
# and mode, plus a .migrated marker, else asks a helper and crashes
# ("BUG IN LIBTRACE: Failed to migrate directory").
db="$work/root/private/var/db"
sudo install -d -o 272 -g 272 -m 0751 "$db/diagnostics"
sudo install -d -o 272 -g 272 -m 0755 "$db/uuidtext" "$db/diagnostics/timesync"
for d in diagnostics uuidtext diagnostics/timesync; do
	sudo install -o 272 -g 272 -m 0644 /dev/null "$db/$d/.migrated"
done

# System keybag for the built-in AppleKeyStore (no passcode).
sudo install -d -m 0700 -o 0 -g 0 "$work/root/private/var/keybags"
printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' \
	'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">' \
	'<plist version="1.0"><dict><key>KeyBagKeys</key><data>U1dFRVQ=</data></dict></plist>' |
	sudo install -m 0600 -o 0 -g 0 /dev/stdin "$work/root/private/var/keybags/systembag.kb"

# Ensure /System/Cryptexes/{OS,App} point to the merged cryptex trees.
sudo mkdir -p "$work/root/System/Cryptexes"
for c in OS App; do
	if ! sudo test -e "$work/root/System/Cryptexes/$c" && ! sudo test -L "$work/root/System/Cryptexes/$c"; then
		sudo ln -s "../../private/preboot/Cryptexes/$c" "$work/root/System/Cryptexes/$c"
	fi
done

# Strip non-hint arm64e PAC opcodes in-place so ARMv8.2-A hardware runs userland natively.
if compgen -G "$work/root/System/Library/Caches/com.apple.dyld/dyld_shared_cache_arm64e*" >/dev/null; then
	echo "rewriting arm64e PAC instructions across root image and dyld shared cache..."
	sudo python3 "$script_dir/de-pac-arm64e.py" --root "$work/root"
fi

df -h "$work/root"
sudo umount "$work/root"
# Linux hfsplus decomposes some non-ASCII names (localized Shortcuts examples)
# differently from Apple's tables; let fsck_hfs rewrite them, then verify.
echo "== fsck before repair =="
fsck.hfsplus -f -n "$out" 2>&1 | grep -v 'Illegal name' | tail -25 || true
fsck.hfsplus -f -y "$out" 2>&1 | grep -v 'Illegal name' || true
echo "== fsck after repair =="
fsck.hfsplus -f -n "$out" 2>&1 | tail -25

# XNU's hfs_mountfs reads the extents overflow B-tree from the fork data in the
# volume header. If those blocks hold file data instead of B-tree nodes it dies
# with EIO ("invalid node kInd") and bsd_init never mounts root, so prove the
# layout here rather than on the phone.
echo "== structural check =="
python3 - "$out" <<'PY'
import os, struct, sys
p = sys.argv[1]
size = os.path.getsize(p)
f = open(p, "rb", buffering=0)

def rd(o, n):
    f.seek(o)
    d = f.read(n)
    if len(d) != n:
        sys.exit(f"short read at {o}")
    return d

d = rd(1024, 512)
sig, ver = struct.unpack(">HH", d[0:4])
bs, tb = struct.unpack(">II", d[40:48])
print(f"volume: sig={sig:#06x} ver={ver} blockSize={bs} totalBlocks={tb} file={size}")
bad = []
if sig != 0x4858:
    bad.append("primary volume header is not HFSX")
if tb * bs != size:
    bad.append(f"volume header size {tb*bs} != file size {size}")
asig = struct.unpack(">H", rd(size - 1024, 2))[0]
print(f"alternate volume header sig={asig:#06x}")
if asig != 0x4858:
    bad.append("alternate volume header missing")

for name, o in (("extents", 192), ("catalog", 272), ("attributes", 352)):
    logical, clump, total = struct.unpack(">QII", d[o:o+16])
    start, count = struct.unpack(">II", d[o+16:o+24])
    if not count:
        print(f"{name}: empty fork")
        continue
    nd = rd(start * bs, 512)
    flink, blink, kind, height, nrec = struct.unpack(">IIBBH", nd[0:12])
    depth, root, leafs, fln, lln, nsz = struct.unpack(">HIIIIH", nd[14:34])
    print(f"{name}: logical={logical} blocks={total} extent0=({start},{count}) "
          f"kind={kind} height={height} nrec={nrec} nodeSize={nsz} depth={depth} leaves={leafs}")
    # 8 KiB nodes on a 4 KiB-block volume are normal for a big catalog, so only
    # require a legal HFS+ node size: power of two, 4..32 KiB, block aligned.
    legal = 4096 <= nsz <= 32768 and nsz % bs == 0 and nsz & (nsz - 1) == 0
    if kind != 1 or not legal:
        print(f"  raw@block {start}: {nd[:32].hex()}")
    if kind != 1:
        bad.append(f"{name} B-tree header node kind {kind} != 1")
    if not legal:
        bad.append(f"{name} node size {nsz} is not a legal HFS+ node size for block size {bs}")

if bad:
    for b in bad:
        print("FAIL:", b)
    sys.exit(1)
print("structural check passed")
PY

echo "== read-only remount =="
mkdir -p "$work/verify"
sudo mount -t hfsplus -o loop,ro,force "$out" "$work/verify"
sudo sh -c "find '$work/verify' | wc -l"
sudo sh -c "test -f '$work/verify/usr/lib/dyld' && echo dyld-present || (echo dyld-missing; exit 1)"
sudo umount "$work/verify"
echo "root image verified"
