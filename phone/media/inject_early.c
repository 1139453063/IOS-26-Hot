/*
 * libhot_early.dylib: ios-hyper-style synchronous /private/var restore.
 *
 * Injected by kern.exec_inject into /sbin/launchd.darwin (the real Apple
 * launchd, exec'd by the APFS stage0 right after it mounts ramfs on
 * /private/var and copies the baked /System/var-skel).  The constructor
 * runs before launchd's main(), so:
 *
 *   1. the ios-hyper migration-done markers for this build (24C101) are
 *      laid into the fresh ramfs (mobile, root, Preferences, DataMigration
 *      and ByHost domains, plus Messages' kIMDPersistenceLastBuild);
 *   2. the embedded var_store binary is written to /private/var/local/bin
 *      and `var_store load` is run to completion synchronously;
 *   3. the markers are ensured again after the archive is restored and the
 *      varstore-restored marker is published for libhot_sysfix/runmigrator.
 *
 * Only launchd blocks here.  cfprefsd, com.apple.datamigrator, backboardd
 * and SpringBoard are all started by launchd later, so they see a completed
 * /private/var on the first try instead of an empty ramfs that triggers the
 * migration progress bar on every boot.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "../tools/var_store_blob.h"
#include "early_migration_blob.h"

extern char **environ;

static int g_log_fd = -1;

static void
elog(const char *fmt, ...)
{
	char buf[512];
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);
	if (n <= 0) {
		return;
	}
	if (n > (int)sizeof(buf)) {
		n = (int)sizeof(buf);
	}
	(void)write(2, buf, (size_t)n);
	if (g_log_fd < 0) {
		g_log_fd = open("/private/var/local/early-varstore.log",
		    O_WRONLY | O_CREAT | O_APPEND, 0644);
	}
	if (g_log_fd >= 0) {
		(void)write(g_log_fd, buf, (size_t)n);
	}
}

static int
mkdir_p_owner(const char *path, mode_t mode, uid_t uid, gid_t gid)
{
	char tmp[512];
	size_t len = strlen(path);
	if (len == 0 || len >= sizeof(tmp)) {
		return -1;
	}
	memcpy(tmp, path, len + 1);
	for (size_t i = 1; i < len; i++) {
		if (tmp[i] != '/') {
			continue;
		}
		tmp[i] = 0;
		if (mkdir(tmp, mode) != 0 && errno != EEXIST) {
			return -1;
		}
		tmp[i] = '/';
	}
	if (mkdir(tmp, mode) != 0 && errno != EEXIST) {
		return -1;
	}
	(void)chmod(tmp, mode);
	(void)chown(tmp, uid, gid);
	return 0;
}

static int
write_whole_file(const char *path, const unsigned char *data, size_t len,
    mode_t mode, uid_t uid, gid_t gid)
{
	int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, mode);
	if (fd < 0) {
		return -1;
	}
	size_t off = 0;
	int ok = 0;
	while (off < len) {
		ssize_t n = write(fd, data + off, len - off);
		if (n <= 0) {
			if (n < 0 && errno == EINTR) {
				continue;
			}
			break;
		}
		off += (size_t)n;
	}
	if (off == len) {
		ok = 0;
	} else {
		ok = -1;
	}
	(void)close(fd);
	if (ok == 0) {
		(void)chmod(path, mode);
		(void)chown(path, uid, gid);
	}
	return ok;
}

static int
write_text_file(const char *path, const char *s, mode_t mode, uid_t uid, gid_t gid)
{
	return write_whole_file(path, (const unsigned char *)s, strlen(s), mode, uid, gid);
}

/* stage524: the var_store archive comes from an older boot and contains old
 * copies of /private/var/local/lib/librootfix9.dylib (and the other injected
 * dylibs), so loading it overwrites the fresh binaries the kernel extracted
 * from the boot image a moment earlier.  Keep the fresh copies in memory
 * across `var_store load` and put them back before launchd starts daemons. */
struct saved_blob {
	const char *path;
	unsigned char *data;
	size_t len;
	mode_t mode;
};

static void
saved_blob_save(struct saved_blob *b)
{
	struct stat st;
	unsigned char *buf = NULL;
	size_t off = 0;
	int fd = open(b->path, O_RDONLY);

	b->data = NULL;
	b->len = 0;
	b->mode = 0755;
	if (fd < 0) {
		elog("sweet-early: preserve %s: open failed errno=%d\n", b->path, errno);
		return;
	}
	if (fstat(fd, &st) != 0 || st.st_size <= 0 || st.st_size > 32 * 1024 * 1024) {
		elog("sweet-early: preserve %s: bad size %lld errno=%d\n", b->path,
		    (long long)st.st_size, errno);
		(void)close(fd);
		return;
	}
	buf = malloc((size_t)st.st_size);
	if (buf == NULL) {
		elog("sweet-early: preserve %s: malloc failed\n", b->path);
		(void)close(fd);
		return;
	}
	while (off < (size_t)st.st_size) {
		ssize_t n = read(fd, buf + off, (size_t)st.st_size - off);
		if (n <= 0) {
			if (n < 0 && errno == EINTR) {
				continue;
			}
			break;
		}
		off += (size_t)n;
	}
	(void)close(fd);
	if (off != (size_t)st.st_size) {
		elog("sweet-early: preserve %s: short read %zu/%lld\n", b->path, off,
		    (long long)st.st_size);
		free(buf);
		return;
	}
	b->data = buf;
	b->len = off;
	b->mode = st.st_mode & 0777;
	elog("sweet-early: preserved %s (%zu bytes)\n", b->path, b->len);
}

static int
saved_blob_restore(const struct saved_blob *b)
{
	if (b->data == NULL || b->len == 0) {
		return -1;
	}
	if (write_whole_file(b->path, b->data, b->len, b->mode, 0, 0) != 0) {
		elog("sweet-early: restore %s FAILED errno=%d\n", b->path, errno);
		return -1;
	}
	elog("sweet-early: restored fresh %s (%zu bytes)\n", b->path, b->len);
	return 0;
}

static void
write_early_markers(void)
{
	const uid_t mob = 501;

	(void)mkdir_p_owner("/private/var/mobile/Library", 0755, mob, mob);
	(void)mkdir_p_owner("/private/var/mobile/Library/Preferences", 0755, mob, mob);
	(void)mkdir_p_owner("/private/var/mobile/Library/Preferences/ByHost", 0755, mob, mob);
	(void)mkdir_p_owner("/private/var/root/Library", 0755, 0, 0);
	(void)mkdir_p_owner("/private/var/root/Library/Preferences", 0755, 0, 0);
	(void)mkdir_p_owner("/private/var/root/Library/Preferences/ByHost", 0755, 0, 0);
	(void)mkdir_p_owner("/private/var/local", 0777, 0, 0);
	(void)mkdir_p_owner("/private/var/local/bin", 0755, 0, 0);

	/* mobile preferences + ByHost (the empty host id Darwin 26/27 asks for) */
	const char *mob_mig[] = {
		"/private/var/mobile/Library/Preferences/com.apple.migration.plist",
		"/private/var/mobile/Library/Preferences/com.apple.DataMigration.plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.migration..plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.migration.plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.DataMigration..plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.DataMigration.plist",
	};
	for (size_t i = 0; i < sizeof(mob_mig) / sizeof(mob_mig[0]); i++) {
		(void)write_whole_file(mob_mig[i], early_migration_plist,
		    early_migration_plist_len, 0644, mob, mob);
	}
	const char *mob_imd[] = {
		"/private/var/mobile/Library/Preferences/com.apple.imdsmsrecordstore.plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.imdsmsrecordstore..plist",
		"/private/var/mobile/Library/Preferences/ByHost/com.apple.imdsmsrecordstore.plist",
	};
	for (size_t i = 0; i < sizeof(mob_imd) / sizeof(mob_imd[0]); i++) {
		(void)write_whole_file(mob_imd[i], early_imdsms_plist,
		    early_imdsms_plist_len, 0644, mob, mob);
	}

	/* root preferences + ByHost */
	const char *root_mig[] = {
		"/private/var/root/Library/Preferences/com.apple.migration.plist",
		"/private/var/root/Library/Preferences/com.apple.DataMigration.plist",
		"/private/var/root/Library/Preferences/ByHost/com.apple.migration..plist",
		"/private/var/root/Library/Preferences/ByHost/com.apple.migration.plist",
		"/private/var/root/Library/Preferences/ByHost/com.apple.DataMigration..plist",
		"/private/var/root/Library/Preferences/ByHost/com.apple.DataMigration.plist",
	};
	for (size_t i = 0; i < sizeof(root_mig) / sizeof(root_mig[0]); i++) {
		(void)write_whole_file(root_mig[i], early_migration_plist,
		    early_migration_plist_len, 0644, 0, 0);
	}
}

static int
run_var_store_load(void)
{
	const char *path = "/private/var/local/bin/var_store";
	char argv0[] = "var_store";
	char argv1[] = "load";
	char *argv[] = { argv0, argv1, NULL };
	int status = 0;
	pid_t pid;

	pid = fork();
	if (pid < 0) {
		elog("sweet-early: fork var_store failed errno=%d\n", errno);
		return -1;
	}
	if (pid == 0) {
		/* stage539: let var_store's own load timings and path census land in
		 * early-varstore.log (its stdout/stderr used to go nowhere). */
		int lf = open("/private/var/local/early-varstore.log", O_WRONLY | O_CREAT | O_APPEND, 0644);
		if (lf >= 0) {
			dup2(lf, 1);
			dup2(lf, 2);
			if (lf > 2) close(lf);
		}
		/* Do NOT inherit launchd.darwin's DYLD_INSERT_LIBRARIES (which
		 * names this dylib): var_store is dynamically linked and dyld
		 * would load us again, recursing into another var_store load. */
		execve(path, argv, (char *const *)0);
		_exit(127);
	}
	for (int i = 0; i < 2400; i++) {
		pid_t w = waitpid(pid, &status, WNOHANG);
		if (w == pid) {
			int ok = WIFEXITED(status) && WEXITSTATUS(status) == 0;
			elog("sweet-early: var_store load finished pid=%d ok=%d status=0x%x\n",
			    (int)pid, ok, status);
			return ok ? 0 : -1;
		}
		if (w < 0 && errno != EINTR) {
			elog("sweet-early: waitpid var_store failed errno=%d\n", errno);
			return -1;
		}
		usleep(100000);
	}
	elog("sweet-early: var_store load TIMEOUT 240s, killing pid=%d\n", (int)pid);
	(void)kill(pid, SIGKILL);
	(void)waitpid(pid, &status, 0);
	return -1;
}

/* ---- Hot LRCPC2 (`ldapur`) -> plain `ldur` cache patch ----
 *
 * Snapdragon 855 (Cortex-A76, ARMv8.2) has no FEAT_LRCPC2.  The kernel
 * sleh.c emulator traps every ldapur/stlur instruction, and stage548 showed
 * ~70-90k traps/s (libswiftCore/liblc++ refcount and metadata hot spots),
 * burning CPU while the UI runs at 22-30 fps.  Patch the handful of hot
 * `ldapur` instructions in the actual iOS 27.3.1 24C101 dyld shared cache
 * (layout verified against live sleh PCs) to plain `ldur` with the same
 * Rn/Rt/imm.  These are read-only acquire loads on refcount/metadata fields;
 * plain loads keep the same value semantics on our single-cache-coherent
 * A76 and remove the per-access exception.
 */
struct early_insn_patch {
	uint32_t off;
	uint32_t oldword;
	uint32_t newword;
};

static const struct early_insn_patch k_early_patch_01[] = {
	{ 0x1853a48, 0xd9428014, 0xf8428014 }, /* libswiftCore +0x3a48  ldapur x20,[x0,#0x28]  -> ldur */
	{ 0x1853ef8, 0xd9408328, 0xf8408328 }, /* libswiftCore +0x3ef8  ldapur x8,[x25,#8]     -> ldur */
	{ 0x1853efc, 0xd941033b, 0xf841033b }, /* libswiftCore +0x3efc  ldapur x27,[x25,#0x10] -> ldur */
	{ 0x1853f00, 0x9940433c, 0xb840433c }, /* libswiftCore +0x3f00  ldapur w28,[x25,#4]    -> ldur */
	{ 0x1853f04, 0xd9408329, 0xf8408329 }, /* libswiftCore +0x3f04  ldapur x9,[x25,#8]     -> ldur */
	{ 0x18560d0, 0xd9404109, 0xf8404109 }, /* libswiftCore +0x60d0  ldapur x9,[x8,#4]      -> ldur */
	{ 0x18560d4, 0xd940c114, 0xf840c114 }, /* libswiftCore +0x60d4  ldapur x20,[x8,#0xc]   -> ldur */
	{ 0x18560dc, 0xd940410a, 0xf840410a }, /* libswiftCore +0x60dc  ldapur x10,[x8,#4]     -> ldur */
	{ 0x192e3d0, 0xd9418008, 0xf8418008 }, /* libswiftCore +0xde3d0 ldapur x8,[x0,#0x18]   -> ldur */
};
static const struct early_insn_patch k_early_patch_03[] = {
	{ 0x7b0e2a0, 0xd9410008, 0xf8410008 }, /* libc++.1.dylib +0x22a0 ldapur x8,[x0,#0x10] -> ldur */
};

static int
early_patch_cache_file(const char *dir, const char *base, const char *shard,
    const struct early_insn_patch *tab, size_t n)
{
	char path[256];
	int fd, done = 0, already = 0, bad = 0;
	unsigned i;

	snprintf(path, sizeof(path), "%s%s%s", dir, base, shard);
	fd = open(path, O_RDWR);
	if (fd < 0) {
		elog("sweet-early: cache patch open %s FAILED errno=%d\n", path, errno);
		return -1;
	}
	for (i = 0; i < n; i++) {
		uint32_t cur = 0;
		ssize_t r = pread(fd, &cur, sizeof(cur), (off_t)tab[i].off);
		if (r != (ssize_t)sizeof(cur)) {
			bad++;
			continue;
		}
		if (cur == tab[i].newword) {
			already++;
			continue;
		}
		if (cur != tab[i].oldword) {
			elog("sweet-early: cache patch %s+%#x MISMATCH got=%#x want=%#x\n",
			    path, tab[i].off, cur, tab[i].oldword);
			bad++;
			continue;
		}
		if (pwrite(fd, &tab[i].newword, sizeof(tab[i].newword),
		    (off_t)tab[i].off) != (ssize_t)sizeof(tab[i].newword)) {
			elog("sweet-early: cache patch %s+%#x pwrite FAILED errno=%d\n",
			    path, tab[i].off, errno);
			bad++;
			continue;
		}
		done++;
	}
	(void)fsync(fd);
	(void)close(fd);
	elog("sweet-early: cache patch %s: written=%d already=%d bad=%d\n", path, done, already, bad);
	return 0;
}

static void
early_patch_dyld_lrcpc2(void)
{
	static const char *const dirs[] = {
		"/System/Library/Caches/com.apple.dyld/",
		"/System/Cryptexes/OS/System/Library/Caches/com.apple.dyld/",
	};
	for (size_t i = 0; i < sizeof(dirs) / sizeof(dirs[0]); i++) {
		if (early_patch_cache_file(dirs[i], "dyld_shared_cache_arm64e_x1", ".01",
		    k_early_patch_01, sizeof(k_early_patch_01) / sizeof(k_early_patch_01[0])) == 0) {
			early_patch_cache_file(dirs[i], "dyld_shared_cache_arm64e_x1", ".03",
			    k_early_patch_03, sizeof(k_early_patch_03) / sizeof(k_early_patch_03[0]));
			return;
		}
	}
	elog("sweet-early: cache patch: no writable dyld cache under both root paths\n");
}

__attribute__((constructor))
static void
hot_early_init(void)
{
	static bool done;
	const char *name = getprogname();

	if (done) {
		return;
	}
	if (name == NULL) {
		name = "?";
	}
	done = true;

	/* Never let launchd propagate our injection env to the daemons it
	 * spawns (or to our var_store child).  The kernel adds this variable
	 * for launchd.darwin only; clear it as soon as we have been loaded. */
	(void)unsetenv("DYLD_INSERT_LIBRARIES");

	elog("sweet-early: launchd.darwin constructor pid=%d prog=%s -> ios-hyper style var_store restore\n",
	    (int)getpid(), name);

	/* One-shot per boot: ramfs is fresh each boot, so an existing marker
	 * means a later process somehow loaded this dylib; never recurse. */
	(void)mkdir_p_owner("/private/var/local", 0777, 0, 0);
	{
		int started = open("/private/var/local/early-launchd-started",
		    O_WRONLY | O_CREAT | O_EXCL, 0644);
		if (started < 0 && errno == EEXIST) {
			elog("sweet-early: early-launchd-started exists -> skip duplicate restore\n");
			return;
		}
		if (started >= 0) {
			(void)close(started);
		}
	}

	/* First lay the migration-done markers into the fresh ramfs (same data
	 * ios-hyper bakes into its Data skeleton). */
	write_early_markers();

	/* stage524: preserve the freshly extracted injected binaries before the
	 * old var_store snapshot overwrites them with its copies. */
	{
		static const char *const keep_paths[] = {
			"/private/var/local/lib/librootfix9.dylib",
			"/private/var/local/lib/libhot_sysfix.dylib",
			"/private/var/local/lib/liblogdhid.dylib",
			"/private/var/local/lib/libhot_early.dylib",
			"/private/var/local/bin/runmigrator",
			/* stage542: the overlay's HotMetal2 bundle must win over the old
			 * var_store archive, otherwise ArcturusEngine updates never load. */
			"/private/var/local/HotMetal2.bundle/Info.plist",
			"/private/var/local/HotMetal2.bundle/Info.plist.turnip",
			"/private/var/local/HotMetal2.bundle/libvulkan_freedreno.dylib",
			"/private/var/local/HotMetal2.bundle/ArcturusEngine",
		};
		struct saved_blob keep_blobs[sizeof(keep_paths) / sizeof(keep_paths[0])];
		size_t nkeep = sizeof(keep_paths) / sizeof(keep_paths[0]);
		for (size_t i = 0; i < nkeep; i++) {
			keep_blobs[i].path = keep_paths[i];
			saved_blob_save(&keep_blobs[i]);
		}
		if (write_whole_file("/private/var/local/bin/var_store", var_store_blob,
		    var_store_blob_len, 0755, 0, 0) != 0) {
			elog("sweet-early: writing var_store binary FAILED errno=%d\n", errno);
		} else {
			elog("sweet-early: wrote var_store (%u bytes), loading /private/var...\n",
			    var_store_blob_len);
			if (run_var_store_load() == 0) {
				(void)write_text_file("/private/var/local/varstore-restored-by-init",
				    "1\n", 0644, 0, 0);
			} else {
				(void)write_text_file("/private/var/local/varstore-restored-by-init",
				    "0\n", 0644, 0, 0);
			}
			/* Put the boot image's fresh dylibs back on top of the archive's
			 * old copies before launchd starts the migrator job. */
			for (size_t i = 0; i < nkeep; i++) {
				(void)saved_blob_restore(&keep_blobs[i]);
				free(keep_blobs[i].data);
			}
		}
	}
	/* Ensure the markers are final even if the store carried an older copy. */
	write_early_markers();
	(void)write_text_file("/private/var/local/varstore-restored", "1\n", 0644, 0, 0);
	early_patch_dyld_lrcpc2();
	elog("sweet-early: done; handing launchd.darwin a complete /private/var\n");
}