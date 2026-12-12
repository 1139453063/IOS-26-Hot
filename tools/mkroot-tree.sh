#!/bin/bash
# Assemble the SWEET iOS root as a plain directory tree (no HFS image).
#
#   mkroot-tree.sh OS.dmg SYSTEMOS.dmg APPOS.dmg OUTDIR
#
# Same layout rules as tools/mkiosroot.sh, but the copy target is an ordinary
# directory, so it runs with no CAP_SYS_ADMIN: mount the APFS images through
# apfs-fuse inside an unprivileged user namespace and rsync the trees.
# Ownership is deliberately not preserved (unmappable in a userns): the tree is
# stored to tar with --owner=0 --group=0 and the few special owners are applied
# later, inside a privileged guest, with chown.
set -euo pipefail

[[ $# -eq 4 ]] || { sed -n '2,10p' "$0"; exit 2; }
os=$(realpath "$1") sysos=$(realpath "$2") appos=$(realpath "$3") out=$4

work=$(mktemp -d)
mounts=()
cleanup() {
	for m in "${mounts[@]}"; do
		mountpoint -q "$m" && fusermount3 -u "$m" 2>/dev/null || true
	done
}
trap cleanup EXIT

apfs_mount() {
	local img=$1 tag=$2
	ln -s "$img" "$work/$tag.dmg"          # apfs-fuse only parses UDIF by name
	mkdir -p "$work/$tag"
	apfs-fuse -o allow_other "$work/$tag.dmg" "$work/$tag" &
	for _ in $(seq 1 60); do
		[[ -d $work/$tag/root ]] && break
		sleep 2
	done
	[[ -d $work/$tag/root ]] || { echo "apfs-fuse did not export $img" >&2; exit 1; }
	mounts+=("$work/$tag")
}

apfs_mount "$os" os
apfs_mount "$sysos" sysos
apfs_mount "$appos" appos

mkdir -p "$out"
echo "-- os root"
rsync -aH --no-owner --no-group --info=progress2 "$work/os/root/" "$out/"
echo "-- SystemOS cryptex"
rsync -aH --no-owner --no-group --info=progress2 "$work/sysos/root/" "$out/private/preboot/Cryptexes/OS/"
echo "-- AppOS cryptex"
rsync -aH --no-owner --no-group --info=progress2 "$work/appos/root/" "$out/private/preboot/Cryptexes/App/"

dsc=private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld
mkdir -p "$out/System/Library/Caches/com.apple.dyld"
for f in "$out/$dsc"/*; do
	ln "$f" "$out/System/Library/Caches/com.apple.dyld/${f##*/}" 2>/dev/null || true
done
echo "-- dyld cache linked"

for c in OS App; do
	(cd "$out/private/preboot/Cryptexes/$c" && find . ! -type d ! -path './System/Library/Caches/com.apple.dyld/*') |
	while IFS= read -r f; do
		f=${f#./}
		if [ ! -e "$out/$f" ] && [ ! -L "$out/$f" ]; then
			mkdir -p "$out/$(dirname "$f")"
			src="$out/private/preboot/Cryptexes/$c/$f"
			if [ -L "$src" ]; then cp -P "$src" "$out/$f"; else ln "$src" "$out/$f" 2>/dev/null || cp -P "$src" "$out/$f"; fi
		fi
	done
	echo "-- cryptex $c merged"
done

echo "-- tree ready: $(du -sh "$out" | cut -f1), $(find "$out" | wc -l) entries"
