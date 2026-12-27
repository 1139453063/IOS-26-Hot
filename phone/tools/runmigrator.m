/*
 * runmigrator: run one DataMigration plugin by hand, as
 * com.apple.migrationpluginwrapper would, with its os_log output on stderr
 * (run with OS_ACTIVITY_DT_MODE=YES). Signed with the wrapper's entitlements
 * (installd only serves entitled clients).
 *
 *   runmigrator /System/Library/DataClassMigrators/SystemAppMigrator.migrator [disposition] [upgrade]
 */
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <dirent.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

@interface DataClassMigrator : NSObject
+ (id)dataClassMigratorForBundleAtPath:(NSString *)path;
- (BOOL)performMigration;
- (void)setUserDataDisposition:(unsigned int)d;
- (void)setDidUpgrade:(BOOL)u;
- (void)setContext:(NSDictionary *)c;
@end

static int kill_by_comm(const char *want)
{
	int killed = 0;
	size_t wl = strlen(want);
	for (int pid = 1; pid < 3000; pid++) {
		if (pid == getpid()) continue;
		int mib[4] = { CTL_KERN, KERN_PROCARGS2, pid, 0 };
		char buf[2048];
		size_t sz = sizeof(buf);
		if (sysctl(mib, 3, buf, &sz, NULL, 0) != 0 || sz < 4) continue;
		int found = 0;
		/* argv[0] is the basename or full path; scan NUL-separated tokens */
		size_t pos = sizeof(int);
		while (pos < sz) {
			const char *tok = buf + pos;
			size_t tl = strnlen(tok, sz - pos);
			if (tl == wl && memcmp(tok, want, wl) == 0) { found = 1; break; }
			const char *slash = strrchr(tok, '/');
			if (slash && strcmp(slash + 1, want) == 0) { found = 1; break; }
			pos += tl + 1;
		}
		if (found && kill(pid, SIGKILL) == 0) killed++;
	}
	return killed;
}

static void rm_rf(const char *path)
{
	struct stat st;
	if (lstat(path, &st) != 0) return;
	if (S_ISDIR(st.st_mode)) {
		DIR *d = opendir(path);
		if (d) {
			struct dirent *de;
			while ((de = readdir(d))) {
				if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
				char child[1024];
				snprintf(child, sizeof(child), "%s/%s", path, de->d_name);
				rm_rf(child);
			}
			closedir(d);
		}
		rmdir(path);
	} else {
		unlink(path);
	}
}

static int purge_ls_db(void)
{
	const char *dir = "/private/var/mobile/Library/Caches";
	DIR *d = opendir(dir);
	if (!d) return -1;
	int n = 0;
	struct dirent *de;
	while ((de = readdir(d))) {
		if (strncmp(de->d_name, "com.apple.LaunchServices-", 25) != 0) continue;
		char p[1024];
		snprintf(p, sizeof(p), "%s/%s", dir, de->d_name);
		rm_rf(p);
		n++;
	}
	closedir(d);
	return n;
}

static void stage(int n, const char *s)
{
	int fd = open("/private/var/mobile/r.stage", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (fd >= 0) {
		char buf[128];
		int len = snprintf(buf, sizeof(buf), "%d %s\n", n, s ? s : "");
		if (len > 0) write(fd, buf, (size_t)len);
		close(fd);
	}
	fprintf(stderr, "runmigrator stage %d: %s\n", n, s ? s : "");
	fflush(stderr);
}

int main(int argc, char **argv)
{
	@autoreleasepool {
		setvbuf(stderr, NULL, _IONBF, 0);
		stage(0, "start");
		const char *bundle = argc > 1 ? argv[1] :
			"/System/Library/DataClassMigrators/00LaunchServicesMigrator.migrator";
		const char *marker = "/private/var/mobile/Library/Caches/runmigrator.done";
		if (access(marker, F_OK) == 0) {
			return 0;
		}
		fprintf(stderr, "runmigrator: bundle=%s\n", bundle);
		fflush(stderr);
		/* Reset LaunchServices state: drop the on-disk DB the deadlocked lsd
		 * is sitting on, then kill lsd so launchd respawns it in the clean
		 * "waiting for seeding" state that the migrator can drive. */
		int purged = purge_ls_db();
		char msg[128];
		snprintf(msg, sizeof(msg), "purged ls db entries=%d errno=%d", purged, errno);
		stage(1, msg);
		int kl = kill_by_comm("lsd");
		snprintf(msg, sizeof(msg), "killed lsd=%d", kl);
		stage(2, msg);
		usleep(2000000);
		stage(3, "after lsd respawn");
		stage(4, "dlopen DataMigration");
		void *dm = dlopen("/System/Library/PrivateFrameworks/DataMigration.framework/DataMigration", RTLD_NOW);
		if (!dm) {
			fprintf(stderr, "dlopen DataMigration: %s\n", dlerror());
			fflush(stderr);
			stage(4, dlerror());
			return 1;
		}
		stage(5, "DataMigration loaded");
		Class dcm = NSClassFromString(@"DataClassMigrator");
		stage(6, "DataClassMigrator looked up");
		if (!dcm) {
			stage(6, "DataClassMigrator missing");
			return 1;
		}
		id m = [dcm dataClassMigratorForBundleAtPath:[NSString stringWithUTF8String:bundle]];
		stage(7, m ? "migrator created" : "migrator nil");
		if (!m) {
			fprintf(stderr, "no migrator from %s\n", bundle);
			fflush(stderr);
			return 1;
		}
		[m setUserDataDisposition:argc > 2 ? (unsigned)atoi(argv[2]) : 0];
		[m setDidUpgrade:argc > 3 ? atoi(argv[3]) != 0 : NO];
		stage(8, "calling performMigration");
		BOOL ok = [m performMigration];
		stage(9, ok ? "performMigration OK" : "performMigration NO");
		fprintf(stderr, "performMigration -> %d\n", ok);
		fflush(stderr);
		if (ok) {
			int fd = open(marker, O_CREAT | O_WRONLY | O_TRUNC, 0644);
			if (fd >= 0) { write(fd, "done\n", 5); close(fd); }
			int ks = kill_by_comm("SpringBoard");
			snprintf(msg, sizeof(msg), "killed SpringBoard=%d", ks);
			stage(10, msg);
		}
		return ok ? 0 : 1;
	}
}
