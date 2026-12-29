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
#include <stdarg.h>
#include <string.h>
#include <stdlib.h>
#include <sys/types.h>
#include <sys/mount.h>
#include <sys/mman.h>
#include <pthread.h>
#include <time.h>
#include <mach/mach_time.h>
#include <os/lock.h>
#include "var_store_blob.h"

@interface DataClassMigrator : NSObject
+ (id)dataClassMigratorForBundleAtPath:(NSString *)path;
- (BOOL)performMigration;
- (void)setUserDataDisposition:(unsigned int)d;
- (void)setDidUpgrade:(BOOL)u;
- (void)setContext:(NSDictionary *)c;
@end

static void *g_proc_h;
static int (*g_listpids)(void *, int);
static int (*g_pname)(int, char *, int);

static void init_libproc(void)
{
	if (g_proc_h) return;
	g_proc_h = dlopen("/usr/lib/libproc.dylib", RTLD_NOW | RTLD_GLOBAL);
	if (!g_proc_h) return;
	g_listpids = (int (*)(void *, int))dlsym(g_proc_h, "proc_listallpids");
	g_pname = (int (*)(int, char *, int))dlsym(g_proc_h, "proc_name");
}

static int proc_action(const char *want, int do_kill)
{
	int found = 0;
	init_libproc();
	if (g_listpids && g_pname) {
		int cnt = g_listpids(NULL, 0);
		if (cnt > 0) {
			int cap = cnt + 64;
			pid_t *pids = malloc(sizeof(pid_t) * cap);
			int n = g_listpids(pids, sizeof(pid_t) * cap);
			for (int i = 0; i < n; i++) {
				pid_t pid = pids[i];
				if (pid <= 0 || pid == getpid()) continue;
				char name[64] = {0};
				int r = g_pname(pid, name, sizeof(name) - 1);
				if (r <= 0) continue;
				if (strcmp(name, want) != 0) continue;
				found++;
				if (do_kill) {
					fprintf(stderr, "runmigrator: libproc killing %s pid=%d\n", name, pid);
					fflush(stderr);
					kill(pid, SIGKILL);
					free(pids);
					return found;
				}
			}
			free(pids);
			return found;
		}
	}
	int mib[4] = { CTL_KERN, KERN_PROC_ALL, 0, 0 };
	size_t sz = 0;
	errno = 0;
	if (sysctl(mib, 3, NULL, &sz, NULL, 0) != 0 || sz == 0) {
		fprintf(stderr, "runmigrator: sysctl KERN_PROC_ALL failed errno=%d\n", errno);
		fflush(stderr);
		return -2;
	}
	struct kinfo_proc *kp = malloc(sz);
	if (!kp) return -3;
	if (sysctl(mib, 3, kp, &sz, NULL, 0) != 0) { free(kp); return -4; }
	int n = (int)(sz / sizeof(struct kinfo_proc));
	for (int i = 0; i < n; i++) {
		pid_t pid = kp[i].kp_proc.p_pid;
		char name[17];
		memcpy(name, kp[i].kp_proc.p_comm, 16);
		name[16] = 0;
		if (strcmp(name, want) != 0 || pid == getpid()) continue;
		found++;
		if (do_kill) {
			fprintf(stderr, "runmigrator: killing %s pid=%d\n", name, pid);
			fflush(stderr);
			kill(pid, SIGKILL);
			free(kp);
			return found;
		}
	}
	free(kp);
	return found;
}

static int kill_by_comm(const char *want)
{
	int n = proc_action(want, 1);
	return n < 0 ? n : n;
}

struct pid_entry {
	pid_t pid;
	char name[64];
};

/* Collect target pids in one enumeration pass. Never call proc_name on a
 * process that we just SIGKILLed: a dying lsd can block proc_name in kernel. */
static int collect_pids(const char *const *wants, int nw, struct pid_entry *out, int max)
{
	int nout = 0;
	init_libproc();
	if (g_listpids && g_pname) {
		int cnt = g_listpids(NULL, 0);
		if (cnt > 0) {
			int cap = cnt + 64;
			pid_t *pids = malloc(sizeof(pid_t) * cap);
			if (!pids) return 0;
			int n = g_listpids(pids, sizeof(pid_t) * cap);
			for (int i = 0; i < n && nout < max; i++) {
				pid_t pid = pids[i];
				if (pid <= 0 || pid == getpid()) continue;
				char name[64] = {0};
				if (g_pname(pid, name, sizeof(name) - 1) <= 0) continue;
				for (int j = 0; j < nw; j++) {
					if (strcmp(name, wants[j]) == 0) {
						out[nout].pid = pid;
						strlcpy(out[nout].name, name, sizeof(out[nout].name));
						nout++;
						break;
					}
				}
			}
			free(pids);
			return nout;
		}
	}
	int mib[4] = { CTL_KERN, KERN_PROC_ALL, 0, 0 };
	size_t sz = 0;
	if (sysctl(mib, 3, NULL, &sz, NULL, 0) != 0 || sz == 0) return 0;
	struct kinfo_proc *kp = malloc(sz);
	if (!kp) return 0;
	if (sysctl(mib, 3, kp, &sz, NULL, 0) != 0) { free(kp); return 0; }
	int n = (int)(sz / sizeof(struct kinfo_proc));
	for (int i = 0; i < n && nout < max; i++) {
		pid_t pid = kp[i].kp_proc.p_pid;
		if (pid <= 0 || pid == getpid()) continue;
		char name[17];
		memcpy(name, kp[i].kp_proc.p_comm, 16);
		name[16] = 0;
		for (int j = 0; j < nw; j++) {
			if (strcmp(name, wants[j]) == 0) {
				out[nout].pid = pid;
				strlcpy(out[nout].name, name, sizeof(out[nout].name));
				nout++;
				break;
			}
		}
	}
	free(kp);
	return nout;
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

static int purge_dir_ls(const char *dir, int do_delete)
{
	DIR *d = opendir(dir);
	if (!d) return -1;
	int n = 0;
	struct dirent *de;
	while ((de = readdir(d))) {
		if (!strstr(de->d_name, "LaunchServices")) continue;
		fprintf(stderr, "runmigrator: lsfile %s/%s%s\n", dir, de->d_name,
		        do_delete ? " (delete)" : " (probe)");
		fflush(stderr);
		if (do_delete) {
			char p[1024];
			snprintf(p, sizeof(p), "%s/%s", dir, de->d_name);
			rm_rf(p);
		}
		n++;
	}
	closedir(d);
	return n;
}

static int purge_ls_db(void)
{
	int total = 0;
	total += purge_dir_ls("/private/var/mobile/Library/Caches", 1);
	total += purge_dir_ls("/private/var/mobile/Library/Preferences", 1);
	total += purge_dir_ls("/private/var/mobile/Library", 1);
	total += purge_dir_ls("/private/var/root/Library/Caches", 1);
	return total < 0 ? 0 : total;
}

static double mono_seconds(void)
{
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
		return 0;
	}
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void stage(int n, const char *s)
{
	double t = mono_seconds();
	int fd = open("/private/var/mobile/r.stage", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (fd >= 0) {
		char buf[192];
		int len = snprintf(buf, sizeof(buf), "%d [t=%.2f] %s\n", n, t, s ? s : "");
		if (len > 0) write(fd, buf, (size_t)len);
		close(fd);
	}
	/* stage539: keep the whole boot timeline, not just the latest line. */
	int lfd = open("/private/var/mobile/r.stage.log", O_CREAT | O_WRONLY | O_APPEND, 0644);
	if (lfd >= 0) {
		char buf[224];
		int len = snprintf(buf, sizeof(buf), "%d [t=%.2f] %s\n", n, t, s ? s : "");
		if (len > 0) write(lfd, buf, (size_t)len);
		close(lfd);
	}
	fprintf(stderr, "runmigrator stage %d: [t=%.2f] %s\n", n, t, s ? s : "");
	fflush(stderr);
}

#include <sys/wait.h>
#include <spawn.h>
extern char **environ;

@interface LSApplicationWorkspace : NSObject
+ (instancetype)defaultWorkspace;
- (BOOL)_LSPrivateRebuildApplicationDatabasesForSystemApps:(BOOL)s internal:(BOOL)i user:(BOOL)u;
- (void)_LSPrivateNoteMigratorRunning;
- (BOOL)applicationIsInstalled:(NSString *)bundleID;
- (NSArray *)allInstalledApplications;
@end

static const char *g_bundle;
static unsigned g_disp;
static BOOL g_upgrade;

static int attempt_datamigration(void)
{
	stage(40, "dm: dlopen DataMigration");
	void *dm = dlopen("/System/Library/PrivateFrameworks/DataMigration.framework/DataMigration", RTLD_NOW);
	if (!dm) {
		stage(41, dlerror());
		return 0;
	}
	stage(42, "dm: DataMigration loaded");
	Class dcm = NSClassFromString(@"DataClassMigrator");
	if (!dcm) {
		stage(43, "dm: DataClassMigrator missing");
		return 0;
	}
	stage(44, "dm: calling dataClassMigratorForBundleAtPath");
	id m = [dcm dataClassMigratorForBundleAtPath:[NSString stringWithUTF8String:g_bundle]];
	stage(45, m ? "dm: migrator created" : "dm: migrator nil");
	if (!m) return 0;
	[m setUserDataDisposition:g_disp];
	[m setDidUpgrade:g_upgrade];
	stage(46, "dm: calling performMigration");
	BOOL ok = [m performMigration];
	stage(47, ok ? "dm: performMigration OK" : "dm: performMigration NO");
	return ok ? 1 : 0;
}

static int attempt_direct_rebuild(void)
{
	stage(50, "direct: getting LSApplicationWorkspace");
	Class wscls = NSClassFromString(@"LSApplicationWorkspace");
	if (!wscls) {
		stage(51, "direct: no LSApplicationWorkspace class");
		return 0;
	}
	LSApplicationWorkspace *ws = [wscls defaultWorkspace];
	stage(52, ws ? "direct: workspace ready" : "direct: defaultWorkspace nil");
	if (!ws) return 0;
	stage(53, "direct: _LSPrivateNoteMigratorRunning");
	[ws _LSPrivateNoteMigratorRunning];
	stage(54, "direct: calling rebuild system/internal/user");
	BOOL ok = [ws _LSPrivateRebuildApplicationDatabasesForSystemApps:YES internal:YES user:YES];
	stage(55, ok ? "direct: rebuild OK" : "direct: rebuild NO");
	return ok ? 1 : 0;
}

static int run_with_timeout(const char *name, int (*fn)(void), int timeout_sec)
{
	(void)fn;
	const char *mode = strcmp(name, "datamigration") == 0 ? "dm" : "direct";
	const char *self = "/private/var/local/lib/librootfix9.dylib";
	char *argv[4];
	argv[0] = (char *)self;
	argv[1] = (char *)"--child";
	argv[2] = (char *)mode;
	argv[3] = NULL;
	pid_t p = 0;
	int rc = posix_spawn(&p, self, NULL, NULL, argv, environ);
	if (rc != 0) {
		char msg[96];
		snprintf(msg, sizeof(msg), "posix_spawn(%s) failed rc=%d", mode, rc);
		stage(30, msg);
		return 0;
	}
	char m[64];
	snprintf(m, sizeof(m), "%s child pid=%d spawned", name, (int)p);
	stage(33, m);
	int status = 0;
	for (int i = 0; i < timeout_sec * 10; i++) {
		pid_t w = waitpid(p, &status, WNOHANG);
		if (w == p) {
			int ok = WIFEXITED(status) && WEXITSTATUS(status) == 0;
			char msg[96];
			snprintf(msg, sizeof(msg), "%s child done ok=%d status=0x%x", name, ok, status);
			stage(31, msg);
			return ok;
		}
		usleep(100000);
	}
	kill(p, SIGKILL);
	for (int j = 0; j < 10; j++) {
		if (waitpid(p, &status, WNOHANG) == p) break;
		usleep(20000);
	}
	char msg[96];
	snprintf(msg, sizeof(msg), "%s TIMEOUT after %ds", name, timeout_sec);
	stage(32, msg);
	return 0;
}


static void mkdir_p(const char *path, mode_t mode)
{
	NSString *p = [NSString stringWithUTF8String:path];
	NSError *err = nil;
	BOOL ok = [[NSFileManager defaultManager] createDirectoryAtPath:p
		withIntermediateDirectories:YES attributes:nil error:&err];
	if (!ok) {
		fprintf(stderr, "prepfix: mkdir_p %s failed: %s\n", path,
			err ? [[err localizedDescription] UTF8String] : "?");
		fflush(stderr);
	}
	chmod(path, mode);
}

static BOOL write_plist_file(NSDictionary *d, NSString *path);

static BOOL write_migration_success_plist(void)
{
	/* Exact iDroid markMigrated state.  Called both early (before cfprefsd and
	 * datamigrator start) and again at stage110 after the prepfix dirs are
	 * ensured. */
	NSDictionary *mig = @{
		@"DMLastMigrationResults": @{ @"buildVersion": @"24C101", @"success": @YES },
		@"DMUserDataDisposition": @{ @"EraseIsRapidReturnToService": @NO,
			@"SyntheticDidUpgrade": @NO, @"buildVersion": @"24C101" },
		@"LastSystemVersion": @"24C101"
	};
	NSString *path = @"/private/var/mobile/Library/Preferences/com.apple.migration.plist";
	BOOL ok = write_plist_file(mig, path);
	if (ok) {
		/* Match the restored file's ownership so cfprefsd does not reject it as
		 * a foreign preference file while it is still in the ramfs. */
		chown([path fileSystemRepresentation], 501, 501);
		chmod([path fileSystemRepresentation], 0644);
	}
	return ok;
}

static BOOL write_plist_file(NSDictionary *d, NSString *path)
{
	NSError *err = nil;
	NSData *data = [NSPropertyListSerialization dataWithPropertyList:d
		format:NSPropertyListBinaryFormat_v1_0 options:0 error:&err];
	if (!data) {
		fprintf(stderr, "prepfix: plist serialize %s failed: %s\n", [path UTF8String],
			err ? [[err localizedDescription] UTF8String] : "?");
		fflush(stderr);
		return NO;
	}
	[[NSFileManager defaultManager] createDirectoryAtPath:[path stringByDeletingLastPathComponent]
		withIntermediateDirectories:YES attributes:nil error:NULL];
	BOOL ok = [data writeToFile:path atomically:YES];
	if (!ok) {
		fprintf(stderr, "prepfix: plist write %s failed\n", [path UTF8String]);
		fflush(stderr);
	}
	return ok;
}

static void remove_path(NSString *path)
{
	NSFileManager *fm = [NSFileManager defaultManager];
	BOOL isDir = NO;
	if ([fm fileExistsAtPath:path isDirectory:&isDir]) {
		[fm removeItemAtPath:path error:NULL];
	} else {
		unlink([path fileSystemRepresentation]);
	}
}

static BOOL move_replace(NSString *src, NSString *dst)
{
	NSString *parent = [dst stringByDeletingLastPathComponent];
	[[NSFileManager defaultManager] createDirectoryAtPath:parent
		withIntermediateDirectories:YES attributes:nil error:NULL];
	struct stat st;
	if (lstat([dst fileSystemRepresentation], &st) == 0) {
		remove_path(dst);
	}
	if (rename([src fileSystemRepresentation], [dst fileSystemRepresentation]) != 0) {
		fprintf(stderr, "prepfix: rename %s -> %s failed errno=%d\n",
			[src UTF8String], [dst UTF8String], errno);
		fflush(stderr);
		return NO;
	}
	return YES;
}

static NSString *read_bundle_id(NSString *appPath)
{
	NSString *infoPath = [appPath stringByAppendingPathComponent:@"Info.plist"];
	NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:infoPath];
	if (![info isKindOfClass:[NSDictionary class]]) return nil;
	id bid = info[@"CFBundleIdentifier"];
	return [bid isKindOfClass:[NSString class]] ? bid : nil;
}

static NSMutableDictionary *existing_bundle_containers(void)
{
	NSMutableDictionary *map = [NSMutableDictionary dictionary];
	NSString *base = @"/private/var/containers/Bundle/Application";
	NSError *err = nil;
	NSArray *entries = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:base error:&err];
	if (!entries) {
		fprintf(stderr, "prepfix: list %s failed: %s\n", [base UTF8String],
			err ? [[err localizedDescription] UTF8String] : "?");
		fflush(stderr);
		return map;
	}
	for (NSString *name in entries) {
		NSString *dir = [base stringByAppendingPathComponent:name];
		struct stat st;
		if (lstat([dir fileSystemRepresentation], &st) != 0 || !S_ISDIR(st.st_mode)) continue;
		NSString *metaPath = [dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"];
		NSDictionary *meta = [NSDictionary dictionaryWithContentsOfFile:metaPath];
		if (![meta isKindOfClass:[NSDictionary class]]) continue;
		id bid = meta[@"MCMMetadataIdentifier"];
		if ([bid isKindOfClass:[NSString class]]) map[bid] = dir;
	}
	return map;
}

static NSString *new_bundle_container(NSString *bundleID)
{
	NSString *uuid = [[[NSUUID UUID] UUIDString] uppercaseString];
	NSString *base = @"/private/var/containers/Bundle/Application";
	NSString *dir = [base stringByAppendingPathComponent:uuid];
	mkdir_p([dir fileSystemRepresentation], 0755);
	NSDictionary *meta = @{
		@"MCMMetadataActiveDPClass": @(-1),
		@"MCMMetadataContentClass": @1,
		@"MCMMetadataCreator": @"com.apple.mobile.installd",
		@"MCMMetadataIdentifier": bundleID,
		@"MCMMetadataInfo": @{ @"com.apple.MobileInstallation.ContentProtectionClass": @(-1) },
		@"MCMMetadataOwnership": @{ @"gid": @33, @"mode": @"u+rwx,g+rx,o+rx", @"uid": @33, @"version": @1 },
		@"MCMMetadataSchemaVersion": @1,
		@"MCMMetadataUUID": uuid,
		@"MCMMetadataVersion": @11,
	};
	NSString *metaPath = [dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"];
	if (!write_plist_file(meta, metaPath)) return nil;
	return dir;
}

static int stage_one_app(NSString *src, NSString *appName, NSMutableDictionary *containers,
	char *outID, size_t outIDLen)
{
	NSString *bid = read_bundle_id(src);
	if (!bid) {
		fprintf(stderr, "prepfix: stage skip %s (no CFBundleIdentifier)\n", [appName UTF8String]);
		fflush(stderr);
		return -1;
	}
	if (outID && outIDLen) snprintf(outID, outIDLen, "%s", [bid UTF8String]);
	NSString *dir = containers[bid];
	if (!dir) {
		dir = new_bundle_container(bid);
		if (!dir) return -2;
		containers[bid] = dir;
	}
	NSString *dst = [dir stringByAppendingPathComponent:appName];
	if (!move_replace(src, dst)) return -3;
	return 1;
}

static int clear_ls_caches(void)
{
	static const char *parents[] = {
		"/private/var/mobile/Containers/Data/InternalDaemon",
		"/private/var/containers/Data/InternalDaemon",
		"/private/var/containers/Data/System",
		NULL
	};
	int seen = 0, deleted = 0;
	for (int i = 0; parents[i]; i++) {
		DIR *pd = opendir(parents[i]);
		if (!pd) {
			fprintf(stderr, "prepfix: cs parent %s errno=%d\n", parents[i], errno);
			fflush(stderr);
			continue;
		}
		struct dirent *pe;
		while ((pe = readdir(pd))) {
			if (!strcmp(pe->d_name, ".") || !strcmp(pe->d_name, "..")) continue;
			char cache[1024];
			snprintf(cache, sizeof(cache), "%s/%s/Library/Caches", parents[i], pe->d_name);
			DIR *cd = opendir(cache);
			if (!cd) continue;
			struct dirent *ce;
			while ((ce = readdir(cd))) {
				const char *nm = ce->d_name;
				if (!strncmp(nm, "SystemDataOnly-", 15)) nm += 15;
				size_t len = strlen(nm);
				if (strncmp(nm, "com.apple.LaunchServices-", 25) != 0) continue;
				if (len < 9 || strcmp(nm + len - 8, ".csstore") != 0) continue;
				seen++;
				char p[1200];
				snprintf(p, sizeof(p), "%s/%s", cache, ce->d_name);
				fprintf(stderr, "prepfix: ls csstore %s\n", p);
				fflush(stderr);
				if (unlink(p) == 0) deleted++;
			}
			closedir(cd);
		}
		closedir(pd);
	}
	fprintf(stderr, "prepfix: csstore seen=%d deleted=%d\n", seen, deleted);
	fflush(stderr);
	return deleted;
}

/* ---- stage503: adopt the restored LaunchServices csstore into this boot's
 * lsd container ---------------------------------------------------------
 * var_store restores /private/var from an earlier boot, csstore included, but
 * containermanagerd has already made lsd a fresh container (a new UUID) by the
 * time the load runs, so lsd sees an empty Library/Caches and cold-scans
 * /Applications (~24 min on sweet's UFS).  Before lsd is killed in stage107,
 * copy the largest restored csstore of each name (plain and SystemDataOnly-)
 * into the Library/Caches of every InternalDaemon container whose metadata
 * says com.apple.lsd, so the lsd launchd starts after stage107 finds a ready
 * 265-app database. */
static void adopt_ls_csstore(NSSet *only)
{
	static const char *parents[] = {
		"/private/var/mobile/Containers/Data/InternalDaemon",
		"/private/var/containers/Data/InternalDaemon",
		NULL
	};
	NSMutableDictionary *best = [NSMutableDictionary dictionary];
	NSMutableDictionary *bestSize = [NSMutableDictionary dictionary];
	int seen = 0;
	for (int p = 0; parents[p]; p++) {
		NSArray *ents = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:[NSString stringWithUTF8String:parents[p]] error:NULL];
		for (NSString *e in ents) {
			NSString *cache = [NSString stringWithFormat:@"%s/%@/Library/Caches", parents[p], e];
			NSArray *fs = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:cache error:NULL];
			for (NSString *f in fs) {
				const char *nm = [f UTF8String];
				const char *base = nm;
				if (!strncmp(base, "SystemDataOnly-", 15)) base += 15;
				size_t len = strlen(nm);
				if (strncmp(base, "com.apple.LaunchServices-", 25) != 0 ||
				    len < 9 || strcmp(nm + len - 8, ".csstore") != 0)
					continue;
				NSString *fp = [cache stringByAppendingPathComponent:f];
				NSDictionary *attr = [[NSFileManager defaultManager] attributesOfItemAtPath:fp error:NULL];
				unsigned long long sz = [attr fileSize];
				seen++;
				if (!bestSize[f] || [bestSize[f] unsignedLongLongValue] < sz) {
					bestSize[f] = @(sz);
					best[f] = fp;
				}
			}
		}
	}
	if (best.count == 0) {
		fprintf(stderr, "prepfix: csstore adopt: no csstore found\n");
		fflush(stderr);
		return;
	}
	int copied = 0, targets = 0;
	for (int p = 0; parents[p]; p++) {
		NSArray *ents = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:[NSString stringWithUTF8String:parents[p]] error:NULL];
		for (NSString *e in ents) {
			NSString *dir = [NSString stringWithFormat:@"%s/%@", parents[p], e];
			if (only && ![only containsObject:dir]) continue;
			NSDictionary *meta = [NSDictionary dictionaryWithContentsOfFile:
				[dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"]];
			if (![meta[@"MCMMetadataIdentifier"] isEqual:@"com.apple.lsd"]) continue;
			targets++;
			NSString *cache = [dir stringByAppendingPathComponent:@"Library/Caches"];
			[[NSFileManager defaultManager] createDirectoryAtPath:cache withIntermediateDirectories:YES attributes:nil error:NULL];
			for (NSString *f in best) {
				NSString *dst = [cache stringByAppendingPathComponent:f];
				NSDictionary *ds = [[NSFileManager defaultManager] attributesOfItemAtPath:dst error:NULL];
				if (ds && [ds fileSize] >= [bestSize[f] unsignedLongLongValue]) continue;
				[[NSFileManager defaultManager] removeItemAtPath:dst error:NULL];
				if ([[NSFileManager defaultManager] copyItemAtPath:best[f] toPath:dst error:NULL]) {
					copied++;
					fprintf(stderr, "prepfix: csstore adopt: %s -> %s (%llu bytes)\n", [best[f] UTF8String],
						[dst UTF8String], [bestSize[f] unsignedLongLongValue]);
					fflush(stderr);
				}
			}
		}
	}
	fprintf(stderr, "prepfix: csstore adopt: %d files seen, %lu names, %d lsd containers, %d copies\n",
		seen, (unsigned long)best.count, targets, copied);
	fflush(stderr);
}

/* ---- stage504: lsd container census (before/after the stage107 kill) --- */
static int lsd_keys(NSMutableSet *keys)
{
	static const char *parents[] = {
		"/private/var/mobile/Containers/Data/InternalDaemon",
		"/private/var/containers/Data/InternalDaemon",
		NULL
	};
	[keys removeAllObjects];
	for (int p = 0; parents[p]; p++) {
		NSArray *ents = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:[NSString stringWithUTF8String:parents[p]] error:NULL];
		for (NSString *e in ents) {
			NSString *dir = [NSString stringWithFormat:@"%s/%@", parents[p], e];
			NSDictionary *meta = [NSDictionary dictionaryWithContentsOfFile:
				[dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"]];
			if (![meta[@"MCMMetadataIdentifier"] isEqual:@"com.apple.lsd"]) continue;
			[keys addObject:dir];
		}
	}
	return (int)keys.count;
}

static void lsd_dump(NSString *tag)
{
	NSMutableSet *ks = [NSMutableSet set];
	lsd_keys(ks);
	for (NSString *dir in ks) {
		NSDictionary *meta = [NSDictionary dictionaryWithContentsOfFile:
			[dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"]];
		NSString *uuid = meta[@"MCMMetadataUUID"] ?: @"?";
		NSString *cache = [dir stringByAppendingPathComponent:@"Library/Caches"];
		NSArray *fs = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:cache error:NULL];
		NSMutableArray *sizes = [NSMutableArray array];
		for (NSString *f in fs) {
			if ([f rangeOfString:@"LaunchServices"].location == NSNotFound) continue;
			NSDictionary *attr = [[NSFileManager defaultManager] attributesOfItemAtPath:[cache stringByAppendingPathComponent:f] error:NULL];
			[sizes addObject:[NSString stringWithFormat:@"%@:%llu", f, [attr fileSize]]];
		}
		fprintf(stderr, "prepfix: lsd dump[%s]: %s uuid=%s caches=[%s]\n", [tag UTF8String], [dir UTF8String],
			[uuid UTF8String], [[sizes componentsJoinedByString:@","] UTF8String]);
	}
	fprintf(stderr, "prepfix: lsd dump[%s]: total=%lu\n", [tag UTF8String], (unsigned long)ks.count);
	fflush(stderr);
}

static int unlink_if_staged_symlink(NSString *path)
{
	struct stat st;
	if (lstat([path fileSystemRepresentation], &st) != 0) return 0;
	if (!S_ISLNK(st.st_mode)) return 0;
	char buf[1024];
	ssize_t n = readlink([path fileSystemRepresentation], buf, sizeof(buf) - 1);
	if (n <= 0) return 0;
	buf[n] = 0;
	if (strstr(buf, "/staged_system_apps/") == NULL) return 0;
	if (unlink([path fileSystemRepresentation]) == 0) {
		fprintf(stderr, "prepfix: unlinked %s -> %s\n", [path UTF8String], buf);
		fflush(stderr);
		return 1;
	}
	fprintf(stderr, "prepfix: unlink %s failed errno=%d\n", [path UTF8String], errno);
	fflush(stderr);
	return -errno;
}

static void stage_system_apps(void)
{
	NSString *staged = @"/private/var/staged_system_apps";
	NSString *bundles = @"/private/var/containers/Bundle/Application";
	NSString *pruned = [staged stringByAppendingPathComponent:@".pruned"];
	mkdir_p([bundles fileSystemRepresentation], 0755);
	NSMutableDictionary *containers = existing_bundle_containers();
	fprintf(stderr, "prepfix: existing bundle containers=%lu\n", (unsigned long)containers.count);
	fflush(stderr);

	NSSet *posters = [NSSet setWithObjects:@"AegirProxyApp.app", @"EmojiPoster.app",
		@"GradientPoster.app", @"KaleidoscopePosterApp.app", @"PridePosterApp.app",
		@"UnityPosterApp.app", @"WeatherPosterApp.app", nil];

	int moved = 0, failed = 0, prunedN = 0, skipped = 0;
	NSError *err = nil;
	NSArray *entries = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:staged error:&err];
	if (!entries) {
		fprintf(stderr, "prepfix: list %s failed: %s\n", [staged UTF8String],
			err ? [[err localizedDescription] UTF8String] : "?");
		fflush(stderr);
	} else {
		fprintf(stderr, "prepfix: staged_system_apps entries=%lu\n", (unsigned long)entries.count);
		fflush(stderr);
		for (NSString *name in entries) {
			if (![name hasSuffix:@".app"]) continue;
			NSString *src = [staged stringByAppendingPathComponent:name];
			struct stat st;
			if (lstat([src fileSystemRepresentation], &st) != 0) continue;
			if (!S_ISDIR(st.st_mode)) {
				fprintf(stderr, "prepfix: staged entry not dir: %s\n", [name UTF8String]);
				fflush(stderr);
				skipped++;
				continue;
			}
			if ([posters containsObject:name]) {
				mkdir_p([pruned fileSystemRepresentation], 0755);
				NSString *dst = [pruned stringByAppendingPathComponent:name];
				if (move_replace(src, dst)) {
					prunedN++;
					fprintf(stderr, "prepfix: pruned %s\n", [name UTF8String]);
					fflush(stderr);
				} else failed++;
				continue;
			}
			char bid[256] = {0};
			int r = stage_one_app(src, name, containers, bid, sizeof(bid));
			if (r > 0) {
				moved++;
				NSString *bidStr = [NSString stringWithUTF8String:bid];
				NSString *cdir = bidStr ? containers[bidStr] : nil;
				fprintf(stderr, "prepfix: staged %s -> %s (%s)\n",
					[name UTF8String], cdir ? [cdir UTF8String] : "?", bid);
				fflush(stderr);
			} else {
				failed++;
			}
		}
	}

	/* Poster proxy apps still sitting in /Applications: unlink symlink or prune dir */
	for (NSString *name in posters) {
		NSString *p = [@"/Applications" stringByAppendingPathComponent:name];
		struct stat st;
		if (lstat([p fileSystemRepresentation], &st) != 0) continue;
		if (S_ISLNK(st.st_mode)) {
			unlink([p fileSystemRepresentation]);
		} else if (S_ISDIR(st.st_mode)) {
			mkdir_p([pruned fileSystemRepresentation], 0755);
			NSString *dst = [pruned stringByAppendingPathComponent:name];
			if (move_replace(p, dst)) prunedN++;
		}
	}

	NSArray *apps = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:@"/Applications" error:NULL];
	int unlinked = 0, unlinkRO = 0;
	for (NSString *name in apps) {
		NSString *p = [@"/Applications" stringByAppendingPathComponent:name];
		int u = unlink_if_staged_symlink(p);
		if (u > 0) unlinked++;
		else if (u < 0) unlinkRO++;
	}

	int placeholderMoved = 0;
	NSArray *ph = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:@"/System/Library/AppPlaceholders" error:NULL];
	for (NSString *name in ph) {
		if (![name hasSuffix:@".app"] || [posters containsObject:name]) continue;
		NSString *src = [@"/Applications" stringByAppendingPathComponent:name];
		struct stat st;
		if (lstat([src fileSystemRepresentation], &st) != 0 || !S_ISDIR(st.st_mode)) continue;
		char bid[256] = {0};
		int r = stage_one_app(src, name, containers, bid, sizeof(bid));
		if (r > 0) placeholderMoved++;
	}
	fprintf(stderr, "prepfix: stage summary moved=%d placeholder=%d pruned=%d failed=%d skipped=%d symlink_unlinked=%d symlink_err=%d containers=%lu\n",
		moved, placeholderMoved, prunedN, failed, skipped, unlinked, unlinkRO, (unsigned long)containers.count);
	fflush(stderr);
}


/* ---- stage493: offline system-app staging from the hidden APFS root ----
 * stage0 mounts a fresh ramfs over /private/var, which hides the real
 * /private/var/staged_system_apps directory on the read-only APFS root
 * (52 iOS 27 removable system apps: AppStore, MobileSafari, Photos, ...).
 * The APFS driver supports a second read-only mount of /dev/ufsroot0 and
 * shares the already-open device, so we mount the root again below our
 * ramfs, copy the 52 apps into iDroid-style bundle containers, then restart
 * installd/lsd so LaunchServices registers them during its first scan. */
static int copy_tree_at(const char *src, const char *dst,
	unsigned long long *bytes_out, int *files_out)
{
	struct stat st;
	if (lstat(src, &st) != 0) return -1;
	if (S_ISLNK(st.st_mode)) {
		char buf[4096];
		ssize_t n = readlink(src, buf, sizeof(buf) - 1);
		if (n <= 0) return -1;
		buf[n] = 0;
		unlink(dst);
		if (symlink(buf, dst) != 0) return -1;
		(void)lchown(dst, st.st_uid, st.st_gid);
		(*files_out)++;
		return 0;
	}
	if (S_ISDIR(st.st_mode)) {
		mkdir(dst, 0755);
		DIR *d = opendir(src);
		if (!d) return -1;
		struct dirent *de;
		int rc = 0;
		while ((de = readdir(d))) {
			if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
			char sp[4096], dp[4096];
			int sn = snprintf(sp, sizeof(sp), "%s/%s", src, de->d_name);
			int dn = snprintf(dp, sizeof(dp), "%s/%s", dst, de->d_name);
			if (sn <= 0 || sn >= (int)sizeof(sp) || dn <= 0 || dn >= (int)sizeof(dp)) {
				rc = -1; break;
			}
			if (copy_tree_at(sp, dp, bytes_out, files_out) != 0) { rc = -1; break; }
		}
		closedir(d);
		(void)chown(dst, st.st_uid, st.st_gid);
		(void)chmod(dst, st.st_mode & 07777);
		return rc;
	}
	if (S_ISREG(st.st_mode)) {
		int in = open(src, O_RDONLY);
		if (in < 0) return -1;
		int out = open(dst, O_WRONLY | O_CREAT | O_TRUNC, 0644);
		if (out < 0) { close(in); return -1; }
		char *buf = malloc(1 << 20);
		if (!buf) { close(in); close(out); return -1; }
		int rc = 0;
		for (;;) {
			ssize_t n = read(in, buf, 1 << 20);
			if (n == 0) break;
			if (n < 0) { if (errno == EINTR) continue; rc = -1; break; }
			ssize_t off = 0;
			while (off < n) {
				ssize_t w = write(out, buf + off, (size_t)(n - off));
				if (w < 0) { if (errno == EINTR) continue; rc = -1; break; }
				off += w;
			}
			if (rc != 0) break;
			*bytes_out += (unsigned long long)n;
		}
		free(buf);
		(void)fchown(out, st.st_uid, st.st_gid);
		(void)fchmod(out, st.st_mode & 07777);
		close(out);
		close(in);
		if (rc == 0) (*files_out)++;
		return rc;
	}
	return 0;
}

static int mount_rootfs_ro(NSString **outPath)
{
	NSString *mp = @"/private/var/rootfs-ro";
	mkdir_p("/private/var/rootfs-ro", 0755);
	struct stat st;
	NSString *staged = [mp stringByAppendingPathComponent:@"private/var/staged_system_apps"];
	if (stat([staged fileSystemRepresentation], &st) == 0 && S_ISDIR(st.st_mode)) {
		fprintf(stderr, "prepfix: rootfs-ro already mounted at %s\n", [mp UTF8String]);
		fflush(stderr);
		if (outPath) *outPath = staged;
		return 0;
	}
	errno = 0;
	int r = mount("apfs", [mp fileSystemRepresentation], MNT_RDONLY, "/dev/ufsroot0");
	int e = errno;
	fprintf(stderr, "prepfix: mount apfs /dev/ufsroot0 -> %s rc=%d errno=%d (%s)\n",
		[mp UTF8String], r, e, strerror(e));
	fflush(stderr);
	if (r != 0) return -e;
	if (stat([staged fileSystemRepresentation], &st) != 0 || !S_ISDIR(st.st_mode)) {
		fprintf(stderr, "prepfix: rootfs-ro staged_system_apps missing errno=%d\n", errno);
		fflush(stderr);
		return -ENOENT;
	}
	if (outPath) *outPath = staged;
	return 0;
}

static int stage_one_app_copy(const char *src, const char *appName, NSMutableDictionary *containers,
	char *outID, size_t outIDLen, unsigned long long *bytes_out)
{
	@autoreleasepool {
		NSString *srcs = [NSString stringWithUTF8String:src];
		NSString *bid = read_bundle_id(srcs);
		if (!bid) {
			fprintf(stderr, "prepfix: stagedcopy skip %s (no CFBundleIdentifier)\n", appName);
			fflush(stderr);
			return -1;
		}
		if (outID && outIDLen) snprintf(outID, outIDLen, "%s", [bid UTF8String]);
		NSString *dir = containers[bid];
		if (!dir) {
			dir = new_bundle_container(bid);
			if (!dir) return -2;
			containers[bid] = dir;
		}
		NSString *dst = [dir stringByAppendingPathComponent:[NSString stringWithUTF8String:appName]];
		struct stat dstst;
		if (lstat([dst fileSystemRepresentation], &dstst) == 0) {
			fprintf(stderr, "prepfix: stagedcopy skip existing %s\n", appName);
			fflush(stderr);
			return 0;
		}
		int nf = 0;
		unsigned long long nb = 0;
		struct timespec ts0, ts1;
		clock_gettime(CLOCK_MONOTONIC, &ts0);
		int cr = copy_tree_at(src, [dst fileSystemRepresentation], &nb, &nf);
		clock_gettime(CLOCK_MONOTONIC, &ts1);
		long ms = (ts1.tv_sec - ts0.tv_sec) * 1000 + (ts1.tv_nsec - ts0.tv_nsec) / 1000000;
		if (bytes_out) *bytes_out += nb;
		fprintf(stderr, "prepfix: stagedcopy %s -> %s (%s) rc=%d files=%d bytes=%llu ms=%ld\n",
			appName, [dst UTF8String], [bid UTF8String], cr, nf, nb, ms);
		fflush(stderr);
		return cr == 0 ? 1 : -3;
	}
}

static int stage_system_apps_from(NSString *staged)
{
	NSString *bundles = @"/private/var/containers/Bundle/Application";
	mkdir_p([bundles fileSystemRepresentation], 0755);
	NSMutableDictionary *containers = existing_bundle_containers();
	fprintf(stderr, "prepfix: stagedcopy start source=%s existing_bundle_containers=%lu\n",
		[staged UTF8String], (unsigned long)containers.count);
	fflush(stderr);
	NSArray *entries = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:staged error:NULL];
	if (!entries) {
		int e = errno;
		fprintf(stderr, "prepfix: stagedcopy list %s failed errno=%d (%s)\n",
			[staged UTF8String], e, strerror(e));
		fflush(stderr);
		return -1;
	}
	int moved = 0, failed = 0, skipped = 0;
	unsigned long long totalBytes = 0;
	for (NSString *name in entries) {
		if (![name hasSuffix:@".app"]) continue;
		NSString *src = [staged stringByAppendingPathComponent:name];
		struct stat st;
		if (lstat([src fileSystemRepresentation], &st) != 0) continue;
		if (!S_ISDIR(st.st_mode)) { skipped++; continue; }
		char bid[256] = {0};
		int r = stage_one_app_copy([src fileSystemRepresentation], [name UTF8String],
			containers, bid, sizeof(bid), &totalBytes);
		if (r > 0) moved++;
		else if (r == 0) skipped++;
		else failed++;
	}
	fprintf(stderr, "prepfix: stagedcopy summary entries=%lu moved=%d skipped=%d failed=%d containers=%lu total_mb=%.1f\n",
		(unsigned long)entries.count, moved, skipped, failed,
		(unsigned long)containers.count, totalBytes / (1024.0 * 1024.0));
	fflush(stderr);
	return (failed == 0 && moved > 0) ? 0 : (moved > 0 ? -failed : -1);
}

/* /System/var-skel ships staged_system_apps as a symlink to /Applications on
 * the read-only APFS System volume. On this layout apps are already installed
 * in /Applications, so staged_system_apps must be an empty writable dir in the
 * /private/var ramfs; otherwise lsd thinks 223 apps are waiting to be staged.
 * Idempotent and runs before the marker check every boot. */
static int ensure_staged_dir_real(void)
{
	const char *p = "/private/var/staged_system_apps";
	struct stat st;
	int changed = 0;
	if (lstat(p, &st) == 0) {
		if (S_ISLNK(st.st_mode)) {
			char buf[512] = {0};
			ssize_t n = readlink(p, buf, sizeof(buf) - 1);
			fprintf(stderr, "prepfix: staged_system_apps is symlink -> %s; replacing with empty dir\n",
				n > 0 ? buf : "?");
			fflush(stderr);
			if (unlink(p) != 0) {
				fprintf(stderr, "prepfix: unlink staged_system_apps failed errno=%d\n", errno);
				fflush(stderr);
				return -1;
			}
			changed = 1;
		} else if (!S_ISDIR(st.st_mode)) {
			unlink(p);
			changed = 1;
		}
	}
	mkdir_p(p, 0755);
	if (changed) {
		fprintf(stderr, "prepfix: staged_system_apps now empty writable directory\n");
		fflush(stderr);
	}
	return changed;
}

/* stage486 left 220 metadata-only UUID containers after rename() failed with
 * EXDEV (staged_system_apps symlink -> read-only /Applications). Remove only
 * containers that have no real .app directory; keep any genuine bundle. */
static int cleanup_empty_bundle_containers(void)
{
	const char *base = "/private/var/containers/Bundle/Application";
	DIR *d = opendir(base);
	if (!d) {
		fprintf(stderr, "prepfix: opendir %s failed errno=%d\n", base, errno);
		fflush(stderr);
		return 0;
	}
	int removed = 0, kept = 0;
	struct dirent *de;
	while ((de = readdir(d))) {
		if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
		char cdir[1024];
		snprintf(cdir, sizeof(cdir), "%s/%s", base, de->d_name);
		struct stat st;
		if (lstat(cdir, &st) != 0 || !S_ISDIR(st.st_mode)) continue;
		int has_app = 0;
		DIR *cd = opendir(cdir);
		if (cd) {
			struct dirent *ce;
			while ((ce = readdir(cd))) {
				size_t l = strlen(ce->d_name);
				if (l <= 4 || strcmp(ce->d_name + l - 4, ".app") != 0) continue;
				char app[1600];
				snprintf(app, sizeof(app), "%s/%s", cdir, ce->d_name);
				struct stat ast;
				if (lstat(app, &ast) == 0 && S_ISDIR(ast.st_mode)) { has_app = 1; break; }
			}
			closedir(cd);
		}
		if (has_app) {
			kept++;
		} else {
			rm_rf(cdir);
			removed++;
		}
	}
	closedir(d);
	fprintf(stderr, "prepfix: bundle containers kept=%d removed_empty=%d\n", kept, removed);
	fflush(stderr);
	return removed;
}

/* mobileactivationd's _perform_sydro_data_migration_tasks() aborts its data
 * migration when the keychain query for com.apple.mobileactivation.ucrt
 * returns -25291 (errSecNotAvailable), because our bring-up keybag is not a
 * real iOS keybag.  The proven HFSX bring-up avoided this by seeding the
 * mobileactivationd Data Ark with the migration-completed flags.  On APFS
 * /private/var is a fresh ramfs every boot and MCM creates the system
 * container lazily when mobileactivationd first starts, so wait for that
 * container and write Library/internal/data_ark.plist as soon as it exists.
 * The first mobileactivationd spawn may still race the write and crash;
 * launchd's respawn then picks up the seeded Data Ark. */
static NSString *find_mobileactivation_container(void)
{
	NSString *base = @"/private/var/containers/Data/System";
	NSFileManager *fm = [NSFileManager defaultManager];
	NSArray *entries = [fm contentsOfDirectoryAtPath:base error:NULL];
	for (NSString *name in entries) {
		if ([name hasPrefix:@"."]) continue;
		NSString *dir = [base stringByAppendingPathComponent:name];
		NSString *meta = [dir stringByAppendingPathComponent:
			@".com.apple.mobile_container_manager.metadata.plist"];
		NSDictionary *d = [NSDictionary dictionaryWithContentsOfFile:meta];
		if (![d isKindOfClass:[NSDictionary class]]) continue;
		id ident = d[@"MCMMetadataIdentifier"];
		if ([ident isKindOfClass:[NSString class]] &&
		    [ident isEqualToString:@"com.apple.mobileactivationd"]) {
			return dir;
		}
	}
	return nil;
}

static BOOL seed_mobileactivation_data_ark(int timeout_sec)
{
	NSString *container = nil;
	int waited_ms = 0;
	for (;;) {
		container = find_mobileactivation_container();
		if (container) break;
		if (waited_ms >= timeout_sec * 1000) break;
		if (waited_ms > 0 && waited_ms % 10000 == 0) {
			NSString *base = @"/private/var/containers/Data/System";
			NSArray *ents = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:base error:NULL];
			fprintf(stderr, "prepfix: waiting %ds for mobileactivationd container; Data/System entries=%lu\n",
				waited_ms / 1000, (unsigned long)ents.count);
			fflush(stderr);
		}
		usleep(200000);
		waited_ms += 200;
	}
	if (!container) {
		fprintf(stderr, "prepfix: mobileactivationd container not found after %ds; data ark NOT seeded\n",
			timeout_sec);
		fflush(stderr);
		return NO;
	}
	NSString *dir = [container stringByAppendingPathComponent:@"Library/internal"];
	mkdir_p([dir fileSystemRepresentation], 0755);
	chown([dir fileSystemRepresentation], 501, 501);
	NSString *path = [dir stringByAppendingPathComponent:@"data_ark.plist"];
	NSDictionary *ark = @{
		@"-ActivationState": @"Activated",
		@"-BrickState": @NO,
		@"-BuildVersion": @"24C101",
		@"-ProductVersion": @"27.3.1",
		@"-DataMigrationCompleted": @YES,
		@"-PreSydroDataMigrationCompleted": @YES
	};
	BOOL ok = write_plist_file(ark, path);
	if (ok) {
		chmod([path fileSystemRepresentation], 0600);
		chown([path fileSystemRepresentation], 501, 501);
		struct stat st;
		BOOL present = stat([path fileSystemRepresentation], &st) == 0;
		fprintf(stderr, "prepfix: mobileactivationd container=%s data_ark=%s (waited %dms, size=%lld)\n",
			[container UTF8String], present ? "seeded" : "MISSING", waited_ms,
			present ? (long long)st.st_size : -1LL);
	} else {
		fprintf(stderr, "prepfix: mobileactivationd container=%s data_ark write FAILED (waited %dms)\n",
			[container UTF8String], waited_ms);
	}
	fflush(stderr);
	return ok;
}


/* Post-lsd LaunchServices rebuild: stage489 showed lsd's own initial scan ends
 * (mtime ~22 min on slow UFS) but SpringBoard still gets nil from
 * -[FBSApplicationLibrary installedApplicationWithBundleIdentifier:@"com.apple.springboard"],
 * crashing in -[SBApplicationController initWithTelephonyStateProvider:].
 * Old HFSX bring-up solved the same class of issue by running lsreg -r
 * (_LSPrivateRebuildApplicationDatabasesForSystemApps:YES internal:YES user:YES)
 * as an entitled helper.  Do that in a background child after lsd is up and
 * write progress to /private/var/mobile/Library/Caches/sweet-lsfix.log. */
static double lsmono_seconds(void)
{
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void lslog(const char *fmt, ...)
{
	char buf[1024];
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);
	if (n < 0) return;
	char tb[1088];
	int tn = snprintf(tb, sizeof(tb), "[t=%.2f] %s", lsmono_seconds(), buf);
	if (tn < 0) return;
	if (tn >= (int)sizeof(tb)) tn = (int)sizeof(tb) - 1;
	int fd = open("/private/var/mobile/Library/Caches/sweet-lsfix.log", O_CREAT | O_WRONLY | O_APPEND, 0644);
	if (fd >= 0) {
		write(fd, tb, (size_t)tn);
		fsync(fd);
		close(fd);
	}
	fprintf(stderr, "lsfix: %s", tb);
	fflush(stderr);
}

static unsigned long ls_count(LSApplicationWorkspace *ws)
{
	@try {
		NSArray *a = [ws allInstalledApplications];
		return [a isKindOfClass:[NSArray class]] ? (unsigned long)a.count : 999999UL;
	} @catch (NSException *e) {
		return 999998UL;
	}
}

static void dump_ls_store(void)
{
	@autoreleasepool {
		NSString *base = @"/private/var/mobile/Containers/Data/InternalDaemon";
		NSFileManager *fm = [NSFileManager defaultManager];
		NSArray *ents = [fm contentsOfDirectoryAtPath:base error:NULL];
		lslog("lsstore: %s entries=%lu\n", [base UTF8String], (unsigned long)ents.count);
		int n = 0;
		for (NSString *e in ents) {
			NSString *caches = [base stringByAppendingPathComponent:[e stringByAppendingPathComponent:@"Library/Caches"]];
			NSArray *fs = [fm contentsOfDirectoryAtPath:caches error:NULL];
			if (!fs) continue;
			for (NSString *f in fs) {
				NSString *name = [f stringByReplacingOccurrencesOfString:@"SystemDataOnly-" withString:@""];
				if (![name hasPrefix:@"com.apple.LaunchServices-"] || ![name hasSuffix:@".csstore"]) continue;
				NSString *src = [caches stringByAppendingPathComponent:f];
				struct stat st;
				if (stat([src fileSystemRepresentation], &st) == 0) {
					lslog("lsstore: found %s size=%lld\n", [src UTF8String], (long long)st.st_size);
					if (n < 4) {
						NSString *dst = [NSString stringWithFormat:@"/private/var/mobile/Library/Caches/sweet-ls-csstore-%d.bin", n];
						NSData *d = [NSData dataWithContentsOfFile:src];
						if (d) {
							[d writeToFile:dst atomically:NO];
							lslog("lsstore: copied -> %s (%lu bytes)\n", [dst UTF8String], (unsigned long)d.length);
							n++;
						}
					}
				}
			}
		}
	}
}
static int lsfix_main(void)
{
	@autoreleasepool {
		int fast = getenv("SWEET_LSFIX_FAST") != NULL;
		lslog("start pid=%d fast=%d\n", (int)getpid(), fast);
		/* lsd is started by launchd around uptime 57-132s; slow path gives it
		 * a moment after we kill it.  Fast path is forked only after lsd (existing
		 * or respawned by the parent) is already up, so just yield briefly. */
		if (fast) usleep(200000); else sleep(12);
		void *mcs = dlopen("/System/Library/Frameworks/MobileCoreServices.framework/MobileCoreServices", RTLD_NOW | RTLD_GLOBAL);
		lslog("dlopen MobileCoreServices=%p err=%s\n", mcs, mcs ? "ok" : (dlerror() ?: "?"));
		Class wscls = NSClassFromString(@"LSApplicationWorkspace");
		lslog("LSApplicationWorkspace class=%p\n", wscls);
		if (!wscls) { sleep(10); wscls = NSClassFromString(@"LSApplicationWorkspace"); }
		if (!wscls) { lslog("class still nil, abort\n"); return 1; }
		/* SpringBoard talks to lsd in the mobile (501) user session; as root,
		 * -[LSApplicationWorkspace defaultWorkspace] blocks forever with no
		 * per-user lsd for uid 0.  Drop to mobile like old lsreg (LSREG_UID=501)
		 * before creating the workspace connection. */
		chmod("/private/var/mobile/Library/Caches/sweet-lsfix.log", 0666);
		if (setgid(501) != 0 || setuid(501) != 0) {
			lslog("setuid(501) failed errno=%d\n", errno);
		} else {
			lslog("dropped to uid=%d gid=%d\n", (int)getuid(), (int)getgid());
		}
		lslog("calling defaultWorkspace as uid=%d\n", (int)getuid());
		LSApplicationWorkspace *ws = [wscls defaultWorkspace];
		lslog("workspace=%p initial total=%lu sb=%d\n", ws, ls_count(ws),
		      ws ? (int)[ws applicationIsInstalled:@"com.apple.springboard"] : -1);
		if (!ws) return 1;
		BOOL sb0 = [ws applicationIsInstalled:@"com.apple.springboard"];
		lslog("initial scan done: sb=%d\n", (int)sb0);
		if (!sb0) {
			/* stage492 proved the explicit rebuild call can block forever
			 * (waiting on installd/MCM state).  stage493 instead stages all
			 * system apps into bundle containers before lsd starts and lets
			 * lsd's own initial scan build the database.  Do not call rebuild
			 * here; only poll briefly and report. */
			for (int i = 0; i < 15; i++) {
				if ([ws applicationIsInstalled:@"com.apple.springboard"]) break;
				usleep(2000000);
			}
		}
		lslog("post-initial: querying sb; running=%d\n", proc_action("SpringBoard", 0));
		BOOL sb = [ws applicationIsInstalled:@"com.apple.springboard"];
		lslog("post-initial: sb=%d; counting workspace\n", (int)sb);
		lslog("final total=%lu sb=%d\n", ls_count(ws), (int)sb);
		if (sb) {
			/* stage533: do not kill an already-running SpringBoard; stage529
			 * showed it is already on screen and killing it caused logout. */
			int sb_count = proc_action("SpringBoard", 0);
			lslog("SpringBoard running=%d; skip kill to avoid logout\n", sb_count);
		}
		if (fast) {
			lslog("fast: skip lsstore dump\n");
		} else {
			dump_ls_store();
		}
		lslog("done\n");
		return sb ? 0 : 2;
	}
}


/* ---- stage494: ios-hyper-style var_store persistence for /private/var ----
 * Embedded var_store_sweet binary (compiled from ios-hyper init/var_store.c)
 * writes /private/var as a two-slot checksummed archive at 16 GiB into
 * /dev/rufsroot0 (past the 13 GiB APFS image), and unpacks it at boot. */
static const char *kVarStorePath = "/private/var/local/bin/var_store";
static const char *kVarStoreLog  = "/private/var/mobile/Library/Caches/sweet-varstore.log";

static int write_var_store_bin(void)
{
	mkdir_p("/private/var/local/bin", 0755);
	int fd = open(kVarStorePath, O_WRONLY | O_CREAT | O_TRUNC, 0755);
	if (fd < 0) {
		fprintf(stderr, "varstore: open %s failed errno=%d\n", kVarStorePath, errno);
		fflush(stderr);
		return -errno;
	}
	const unsigned char *p = var_store_blob;
	size_t left = var_store_blob_len;
	while (left > 0) {
		ssize_t w = write(fd, p, left);
		if (w <= 0) { if (w < 0 && errno == EINTR) continue; close(fd); return -errno; }
		p += w; left -= (size_t)w;
	}
	fsync(fd);
	close(fd);
	chmod(kVarStorePath, 0755);
	fprintf(stderr, "varstore: wrote %u bytes to %s\n", var_store_blob_len, kVarStorePath);
	fflush(stderr);
	return 0;
}

static int run_var_store(const char *a1, const char *a2, int timeout_sec, int background, pid_t *pid_out)
{
	posix_spawn_file_actions_t fa;
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
	posix_spawn_file_actions_addopen(&fa, 1, kVarStoreLog, O_WRONLY | O_CREAT | O_APPEND, 0644);
	posix_spawn_file_actions_addopen(&fa, 2, kVarStoreLog, O_WRONLY | O_CREAT | O_APPEND, 0644);
	char *argv[5];
	int argc = 0;
	argv[argc++] = (char *)kVarStorePath;
	if (a1) argv[argc++] = (char *)a1;
	if (a2) argv[argc++] = (char *)a2;
	argv[argc] = NULL;
	pid_t pid = 0;
	int rc = posix_spawn(&pid, kVarStorePath, &fa, NULL, argv, environ);
	posix_spawn_file_actions_destroy(&fa);
	if (rc != 0) {
		fprintf(stderr, "varstore: posix_spawn(%s) failed rc=%d\n", a1 ? a1 : "?", rc);
		fflush(stderr);
		return -rc;
	}
	if (background) {
		if (pid_out) *pid_out = pid;
		fprintf(stderr, "varstore: spawned background pid=%d args=%s %s\n", (int)pid,
			a1 ? a1 : "", a2 ? a2 : "");
		fflush(stderr);
		return 0;
	}
	int status = 0;
	int loops = timeout_sec > 0 ? timeout_sec * 10 : 600;
	for (int i = 0; i < loops; i++) {
		pid_t w = waitpid(pid, &status, WNOHANG);
		if (w == pid) {
			int ok = WIFEXITED(status) && WEXITSTATUS(status) == 0;
			fprintf(stderr, "varstore: %s %s exited status=0x%x ok=%d\n",
				a1 ? a1 : "", a2 ? a2 : "", status, ok);
			fflush(stderr);
			return ok ? 0 : -1;
		}
		usleep(100000);
	}
	fprintf(stderr, "varstore: %s %s TIMEOUT after %ds -> SIGKILL\n", a1 ? a1 : "", a2 ? a2 : "", timeout_sec);
	fflush(stderr);
	kill(pid, SIGKILL);
	waitpid(pid, &status, 0);
	return -2;
}


/* stage510: userland speed probes. Quantify how slow pure ALU, syscalls,
 * ObjC message sends and file IO are, to pin down the "everything is 30-100x
 * slower than expected" mystery (LS rebuild 25-40min, lsfix defaultWorkspace
 * enumeration crawling for tens of minutes). */
static unsigned long long bench_loop(unsigned long long x)
{
	for (int i = 0; i < 20000000; i++) x = x * 6364136223846793005ULL + 1442695040888963407ULL;
	return x;
}

static double bench_now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void emu_stat(int n, const char *tag)
{
	char buf[384];
	size_t sz = sizeof(buf) - 1;
	if (sysctlbyname("kern.sweet.emu_stats", buf, &sz, NULL, 0) != 0 &&
	    sysctlbyname("machdep.sweet_emu_stats", buf, &sz, NULL, 0) != 0) {
		stage(n, "emu: sysctl unavailable");
		return;
	}
	if (sz >= sizeof(buf)) sz = sizeof(buf) - 1;
	buf[sz] = 0;
	char out[512];
	snprintf(out, sizeof(out), "emu %s: %s", tag, buf);
	stage(n, out);
}

static __attribute__((noinline)) unsigned long tiny_call(unsigned long x)
{
	return x + 1;
}

static long raw_sys_getpid(void)
{
	register long x0 __asm__("x0") = 0;
	__asm__ volatile("mov x16, #20\n\tsvc #0x80" : "+r"(x0) : : "x16", "memory", "cc");
	return x0;
}

static void bench_run(void)
{
	char b[256];
	unsigned long long sink = 0;

	double t0 = bench_now();
	sink ^= bench_loop(88172645463325252ULL);
	double t1 = bench_now();
	snprintf(b, sizeof(b), "bench: intloop 2e7 %.3fs (%.1f Mops/s) sink=%llu", t1 - t0, 20.0 / (t1 - t0 + 1e-9), sink);
	stage(700, b);

	t0 = bench_now();
	for (int i = 0; i < 100000; i++) sink += (unsigned long long)getpid();
	t1 = bench_now();
	snprintf(b, sizeof(b), "bench: getpid 1e5 %.3fs (%.0f/s)", t1 - t0, 1e5 / (t1 - t0 + 1e-9));
	stage(701, b);

	t0 = bench_now();
	int okn = 0;
	for (int i = 0; i < 200; i++) {
		int fd = open("/System/Library/CoreServices/SystemVersion.plist", O_RDONLY);
		if (fd >= 0) {
			char buf[512];
			if (read(fd, buf, sizeof(buf)) > 0) okn++;
			close(fd);
		}
	}
	t1 = bench_now();
	snprintf(b, sizeof(b), "bench: fileread200 %.3fs ok=%d", t1 - t0, okn);
	stage(702, b);

	t0 = bench_now();
	unsigned long acc = 0;
	for (int i = 0; i < 20000; i++) {
		@autoreleasepool {
			NSString *s = [NSString stringWithFormat:@"v%d", i];
			acc += (unsigned long)[s length];
		}
	}
	t1 = bench_now();
	snprintf(b, sizeof(b), "bench: objc2e4 stringWithFormat %.3fs acc=%lu", t1 - t0, acc);
	stage(703, b);

	{
		unsigned long long v = 0;
		size_t sz = sizeof(v);
		if (sysctlbyname("hw.cpufrequency", &v, &sz, NULL, 0) == 0) {
			snprintf(b, sizeof(b), "bench: hw.cpufrequency=%llu Hz", v);
			stage(704, b);
		}
		sz = sizeof(v); v = 0;
		if (sysctlbyname("hw.cpufrequency_max", &v, &sz, NULL, 0) == 0) {
			snprintf(b, sizeof(b), "bench: hw.cpufrequency_max=%llu Hz", v);
			stage(705, b);
		}
		int ncpu = 0; sz = sizeof(ncpu);
		if (sysctlbyname("hw.ncpu", &ncpu, &sz, NULL, 0) == 0) {
			snprintf(b, sizeof(b), "bench: hw.ncpu=%d", ncpu);
			stage(706, b);
		}
	}

	/* stage511: break the ObjC slowness into its parts */
	{
		unsigned long a = 0;
		NSString *cs = @"abcdefgh";
		t0 = bench_now();
		for (int i = 0; i < 200000; i++) a += [cs length];
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: msgsend [s length] 2e5 %.3fs (%.0f ns/op) a=%lu", t1 - t0, (t1 - t0) * 1e9 / 200000.0, a);
		stage(710, b);

		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { NSObject *o = [[NSObject alloc] init]; a += o ? 1 : 0; }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: alloc-init NSObject 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(711, b);

		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { void *p = malloc(48); a += p ? 1 : 0; free(p); }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: malloc48+free 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(712, b);

		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { @autoreleasepool { a += i & 1; } }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: empty @autoreleasepool 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(713, b);

		t0 = bench_now();
		for (int i = 0; i < 200; i++) { @autoreleasepool { NSString *s = [NSString stringWithFormat:@"v%d", i]; a += [s length]; } }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: swf first 200 %.3fs (%.1f us/op)", t1 - t0, (t1 - t0) * 1e6 / 200.0);
		stage(714, b);

		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { @autoreleasepool { NSString *s = [NSString stringWithFormat:@"v%d", i]; a += [s length]; } }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: swf steady 2e4 %.3fs (%.1f us/op)", t1 - t0, (t1 - t0) * 1e6 / 20000.0);
		stage(715, b);

		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { NSString *s = [NSString stringWithFormat:@"v%d", i]; a += [s length]; }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: swf no-pool 2e4 %.3fs (%.1f us/op)", t1 - t0, (t1 - t0) * 1e6 / 20000.0);
		stage(716, b);

		void *pm = mmap(NULL, 8u << 20, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
		if (pm != MAP_FAILED) {
			t0 = bench_now();
			for (int i = 0; i < 2048; i++) ((volatile char *)pm)[i * 4096] = 1;
			t1 = bench_now();
			snprintf(b, sizeof(b), "bench: pagefault 2048 anon pages %.3fs (%.1f us/page)", t1 - t0, (t1 - t0) * 1e6 / 2048.0);
			stage(717, b);
			munmap(pm, 8u << 20);
		}

		pthread_mutex_t bm = PTHREAD_MUTEX_INITIALIZER;
		t0 = bench_now();
		for (int i = 0; i < 100000; i++) { pthread_mutex_lock(&bm); pthread_mutex_unlock(&bm); }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: pthread mutex lock/unlock 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(718, b);
	}

	/* stage512: syscall / primitive / emulator-trap attribution */
	{
		unsigned long a2 = 0;
		emu_stat(720, "bench512 start");

		t0 = bench_now();
		for (int i = 0; i < 100000; i++) a2 += (unsigned long)raw_sys_getpid();
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: raw svc getpid 1e5 %.3fs (%.0f ns/op) a=%lu", t1 - t0, (t1 - t0) * 1e9 / 100000.0, a2);
		stage(721, b);
		emu_stat(722, "after raw_sys");

		t0 = bench_now();
		for (int i = 0; i < 100000; i++) a2 += (unsigned long)mach_absolute_time();
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: mach_absolute_time 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(723, b);

		t0 = bench_now();
		for (int i = 0; i < 100000; i++) a2 += (unsigned long)clock_gettime(CLOCK_MONOTONIC, &(struct timespec){0});
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: clock_gettime 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(724, b);

		t0 = bench_now();
		for (int i = 0; i < 1000000; i++) a2 += tiny_call((unsigned long)i);
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: noinline tiny_call 1e6 %.3fs (%.1f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 1e6);
		stage(725, b);
		emu_stat(726, "after tiny_call");

		static __thread long tls_v;
		t0 = bench_now();
		for (int i = 0; i < 1000000; i++) { tls_v += i; a2 += (unsigned long)tls_v; }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: TLS __thread add 1e6 %.3fs (%.1f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 1e6);
		stage(727, b);

		static volatile long atom_v;
		t0 = bench_now();
		for (int i = 0; i < 1000000; i++) a2 += (unsigned long)__atomic_fetch_add(&atom_v, 1, __ATOMIC_RELAXED);
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: atomic fetch_add 1e6 %.3fs (%.1f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 1e6);
		stage(728, b);
		emu_stat(729, "after atomic");

		os_unfair_lock ul = OS_UNFAIR_LOCK_INIT;
		t0 = bench_now();
		for (int i = 0; i < 100000; i++) { os_unfair_lock_lock(&ul); os_unfair_lock_unlock(&ul); }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: os_unfair_lock 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(730, b);
		emu_stat(731, "after unfair_lock");

		pthread_key_t pk;
		pthread_key_create(&pk, NULL);
		pthread_setspecific(pk, (void *)0x1234);
		t0 = bench_now();
		for (int i = 0; i < 100000; i++) a2 += (unsigned long)pthread_getspecific(pk);
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: pthread_getspecific 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(732, b);

		void *volatile pv = NULL;
		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { void *p = malloc(48); pv = p; a2 += (unsigned long)pv; free(p); }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: malloc48+free guarded 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(733, b);
		emu_stat(734, "after malloc");

		volatile char mbuf[64]; volatile char msrc[64]; mbuf[0] = 1; msrc[0] = 2;
		t0 = bench_now();
		for (int i = 0; i < 100000; i++) { memcpy((void *)mbuf, (const void *)msrc, 64); a2 += (unsigned)mbuf[0]; }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench: memcpy64 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(735, b);

		NSString *cs2 = @"abcdefgh";
		emu_stat(736, "before msgsend");
		t0 = bench_now();
		for (int i = 0; i < 200000; i++) a2 += (unsigned long)[cs2 length];
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench512: msgsend 2e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 200000.0);
		stage(737, b);
		emu_stat(738, "after msgsend");

		emu_stat(739, "before alloc");
		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { NSObject *o = [[NSObject alloc] init]; a2 += o ? 1 : 0; }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench512: alloc-init 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(740, b);
		emu_stat(741, "after alloc");

		emu_stat(742, "before pool");
		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { @autoreleasepool { a2 += (unsigned long)(i & 1); } }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench512: empty pool 2e4 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 20000.0);
		stage(743, b);
		emu_stat(744, "after pool");

		pthread_mutex_t bm2 = PTHREAD_MUTEX_INITIALIZER;
		emu_stat(745, "before mutex");
		t0 = bench_now();
		for (int i = 0; i < 100000; i++) { pthread_mutex_lock(&bm2); pthread_mutex_unlock(&bm2); }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench512: mutex 1e5 %.3fs (%.0f ns/op)", t1 - t0, (t1 - t0) * 1e9 / 100000.0);
		stage(746, b);
		emu_stat(747, "after mutex");

		emu_stat(748, "before swf");
		t0 = bench_now();
		for (int i = 0; i < 20000; i++) { @autoreleasepool { NSString *s = [NSString stringWithFormat:@"v%d", i]; a2 += (unsigned long)[s length]; } }
		t1 = bench_now();
		snprintf(b, sizeof(b), "bench512: swf 2e4 %.3fs (%.1f us/op)", t1 - t0, (t1 - t0) * 1e6 / 20000.0);
		stage(749, b);
		emu_stat(750, "after swf");
		(void)a2;
	}
	fflush(stderr);
}

static int lsd_container_has_csstore(NSString *dir)
{
	NSString *cache = [dir stringByAppendingPathComponent:@"Library/Caches"];
	NSArray *fs = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:cache error:NULL];
	for (NSString *f in fs) {
		const char *nm = [f UTF8String];
		const char *base = nm;
		if (!strncmp(base, "SystemDataOnly-", 15)) base += 15;
		size_t len = strlen(nm);
		if (strncmp(base, "com.apple.LaunchServices-", 25) == 0 &&
		    len >= 9 && strcmp(nm + len - 8, ".csstore") == 0)
			return 1;
	}
	return 0;
}

static int try_spawn_lsfix(int timeout_ms, int *out_status)
{
	/* stage532: do NOT fork() and enter ObjC in the child.  Migrator is
	 * multithreaded (libdispatch/NSFileManager), so the forked child aborted
	 * in +[UMMobileKeyBag initialize]: "may have been in progress in another
	 * thread when fork() was called" (stage531 status 0x6 at t=37.95).  Use
	 * posix_spawn of librootfix9.dylib --child lsfix again (~16s dyld at
	 * worst), but keep it pointed at the already-running restored lsd without
	 * killing lsd first. */
	setenv("SWEET_LSFIX_FAST", "1", 1);
	const char *selfpath = "/private/var/local/lib/librootfix9.dylib";
	char *largs[4] = { (char *)selfpath, (char *)"--child", (char *)"lsfix", NULL };
	pid_t p = 0;
	int rc = posix_spawn(&p, selfpath, NULL, NULL, largs, environ);
	if (rc != 0) {
		fprintf(stderr, "try_spawn_lsfix: posix_spawn rc=%d\n", rc); fflush(stderr);
		if (out_status) *out_status = -rc;
		return 3;
	}
	/* stage534: use a mono_seconds() wall-clock deadline.  The old loop
	 * counted 100ms per usleep iteration, but usleep on this port sleeps
	 * several times longer than requested (stage533 try-1 never timed out). */
	double t_start = mono_seconds();
	double deadline = t_start + (double)timeout_ms / 1000.0;
	int st = 0, done = 0;
	while (mono_seconds() < deadline) {
		pid_t w = waitpid(p, &st, WNOHANG);
		if (w == p || (w < 0 && errno != EINTR)) {
			done = 1;
			break;
		}
		usleep(100000);
	}
	fprintf(stderr, "try_spawn_lsfix: pid=%d done=%d elapsed=%.2fs timeout=%dms\n",
		(int)p, done, mono_seconds() - t_start, timeout_ms); fflush(stderr);
	if (!done) {
		int kr = kill(p, SIGKILL);
		fprintf(stderr, "try_spawn_lsfix: TIMEOUT kill(%d)=%d errno=%d\n",
			(int)p, kr, errno); fflush(stderr);
		int reaped = 0;
		for (int i = 0; i < 30; i++) {
			pid_t w = waitpid(p, &st, WNOHANG);
			if (w == p) { reaped = 1; break; }
			if (w < 0 && errno != EINTR) break;
			usleep(100000);
		}
		fprintf(stderr, "try_spawn_lsfix: timeout reap=%d\n", reaped); fflush(stderr);
		if (out_status) *out_status = -1;
		return 1; /* timeout: likely blocked in defaultWorkspace on an unusable lsd */
	}
	if (out_status) *out_status = st;
	return (WIFEXITED(st) && WEXITSTATUS(st) == 0) ? 0 : 2;
}

static int run_fast_boot_after_restore(void)
{
	char m[192];

	stage(90, "stage524: early-restored fast boot (skip prepfix3; no foreground var_store save)");
	/* stage525: do not race ahead of lsd's fresh InternalDaemon container.
	 * At migrator start only the archived historical lsd containers exist;
	 * lsd itself starts a couple of seconds later and creates a new empty
	 * container.  If we adopt before that, the fresh container stays empty
	 * and the respawned lsd cold-scans all apps.  Wait until lsd is up and
	 * a com.apple.lsd container directory newer than varstore-restored
	 * exists, then seed every container (including the fresh one). */
	int waited_ms = 0, fresh = 0, lsd_up = proc_action("lsd", 0);
	/* stage529: all 7 restored lsd containers already carry csstore on the
	 * fast path (stage528 log fresh=0 waited=5000ms).  The old 25x200ms poll
	 * plus unconditional 1s sleep only added a fixed 6s before adopt.  Check
	 * once; at most wait briefly for lsd itself to appear. */
	if (lsd_up <= 0) {
		for (int i = 0; i < 10; i++) {
			usleep(100000);
			waited_ms += 100;
			lsd_up = proc_action("lsd", 0);
			if (lsd_up > 0) break;
		}
	}
	{
		NSMutableSet *ks = [NSMutableSet set];
		lsd_keys(ks);
		for (NSString *dir in ks) {
			if (!lsd_container_has_csstore(dir)) {
				fresh = 1;
				break;
			}
		}
	}
	snprintf(m, sizeof(m), "stage529 fast: lsd container check fresh=%d lsd_up=%d waited=%dms",
		fresh, lsd_up, waited_ms);
	stage(91, m);
	{
		NSMutableSet *ks = [NSMutableSet set];
		lsd_keys(ks);
		lsd_dump(@"fast-pre");
	}
	stage(92, "fast: lsd_dump done, before adopt_ls_csstore");
	adopt_ls_csstore(nil);
	stage(93, "fast: adopt_ls_csstore done, before kill lsd");

	/* stage533: the lsd inherited from early boot (started before var_store
	 * restored /private/var) never answers defaultWorkspace (stage532 try-1
	 * blocked past 45s).  Always kill it and respawn a fresh lsd after the
	 * restore, then spawn lsfix without an extra sleep and let it wait up to
	 * 300s for lsd's initial scan (stage529 took ~242s). */
	int ls_ok = 0, lst = 0;
	int ls_rc = -1;
	int kl = proc_action("lsd", 1);
	stage(107, "stage533 fast: kill pre-restore lsd, respawn fresh (SpringBoard waits for lsfix)");
	stage(1071, "fast: kill call returned");
	int gone_ms = 0;
	while (proc_action("lsd", 0) > 0 && gone_ms < 30000) {
		usleep(200000);
		gone_ms += 200;
	}
	int still = proc_action("lsd", 0);
	snprintf(m, sizeof(m), "stage533 fast: killed lsd=%d old_gone=%d waited=%dms",
		kl, still == 0, gone_ms);
	stage(108, m);
	sleep(12);   /* > launchd's 10s respawn throttle */
	int lsd_count = 0;
	for (int i = 0; i < 60; i++) {
		lsd_count = proc_action("lsd", 0);
		if (lsd_count > 0) break;
		usleep(500000);
	}
	snprintf(m, sizeof(m), "stage533 fast: lsd respawn count=%d%s", lsd_count,
	         lsd_count > 0 ? "" : " NOT seen after 42s");
	stage(108, m);
	ls_rc = try_spawn_lsfix(300000, &lst);
	ls_ok = (ls_rc == 0);
	snprintf(m, sizeof(m), "stage533 fast: fresh lsd lsfix rc=%d ok=%d status=0x%x",
	         ls_rc, ls_ok, lst);
	stage(122, m);
	if (ls_ok) {
		stage(123, "fastboot: skip foreground var_store save (watcher only)");
		run_var_store("watch", "600", 0, 1, NULL);
		stage(125, "var_store watcher spawned (every 600s)");
	}
	return 0;
}

static int run_prepfix(void)
{
	char sm[256];
	/* stage521: restore the persisted /private/var FIRST, before bench or
	 * directory setup.  backboardd's BKMigrator checks com.apple.migration.plist
	 * at ~43.6s (before the old post-bench load finished), so an empty ramfs
	 * made it launch the 427s DataMigration progress screen every boot. */
	mkdir_p("/private/var/local/bin", 0755);
	mkdir_p("/private/var/mobile/Library/Caches", 0755);
	mkdir_p("/private/var/mobile/Library/Preferences", 0755);
	/* stage522: publish the "already migrated" plist BEFORE var_store load
	 * finishes.  cfprefsd starts around 61s and com.apple.datamigrator around
	 * 62.7s, while var_store load (started ~48.3s) only completes at ~123s;
	 * without this early copy they see an empty ramfs and start DataMigration
	 * (Apple logo + progress bar) on every boot.  var_store load overwrites
	 * this path with the identical saved plist later. */
	if (write_migration_success_plist()) {
		stage(99, "early migration.plist success=true written before var_store load");
	} else {
		stage(99, "early migration.plist write FAILED");
	}
	write_var_store_bin();
	/* stage523: ios-hyper style.  libhot_early.dylib is injected into
	 * launchd.darwin and performs `var_store load` synchronously before
	 * launchd's main() starts.  Do not restore the same archive a second
	 * time here; only fall back to the old in-job load if the pre-launch
	 * restore failed to publish varstore-restored-by-init=1. */
	int init_restored = 0;
	{
		int mf = open("/private/var/local/varstore-restored-by-init", O_RDONLY);
		if (mf >= 0) {
			char mc = 0;
			if (read(mf, &mc, 1) == 1 && mc == '1') init_restored = 1;
			close(mf);
		}
	}
	stage(127, "prepfix: before init_restored branch");
	if (init_restored) {
		stage(98, "stage523: var_store already restored before launchd.darwin main; skipping duplicate load");
	} else {
		/* selftest verified on stage498; do not run it on every boot (it writes slot0 raw) */
		run_var_store("show", NULL, 15, 0, NULL);
		run_var_store("load", NULL, 1200, 0, NULL);
	}
	stage(128, "prepfix: after var_store branch, before existing_bundle_containers");
	/* load() exits 0 both when it restored a slot and when no store
	 * exists, so judge by what actually arrived in the ramfs. */
	int vs_loaded = (existing_bundle_containers().count > 0) ? 1 : 0;
	/* Release libhot_sysfix's BKMigrator worker as soon as /private/var is back. */
	int gate = open("/private/var/local/varstore-restored", O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (gate >= 0) { (void)write(gate, "1\n", 2); close(gate); }
	snprintf(sm, sizeof(sm), "stage494: var_store load -> restored=%d bundle_containers=%lu",
		vs_loaded, (unsigned long)existing_bundle_containers().count);
	stage(129, sm);

	ensure_staged_dir_real();
	stage(126, "prepfix: ensure_staged_dir_real done, before fast-boot branch");
	const char *done = "/private/var/mobile/Library/Caches/sweet-prepfix3.done";
	if (init_restored && vs_loaded && access(done, F_OK) == 0) {
		return run_fast_boot_after_restore();
	}
	if (!vs_loaded && access(done, F_OK) == 0) {
		stage(0, "prepfix3 already done (staged dir ensured)");
		return 0;
	}
	stage(100, "prepfix3 start (iDroid data prep, /Applications kept as system apps)");
	if (getenv("SWEET_BENCH")) bench_run();
	static const char *dirs[] = {
		"tmp", "vm", "boot", "containers/Shared/SystemGroup", "containers/Data/System",
		"containers/Data/InternalDaemon", "containers/Bundle/Application",
		"mobile/Library/Preferences", "mobile/Library/Caches", "mobile/Media",
		"root/Library/Preferences", "root/Library/Caches", "db/timezone",
		"run/lockdown", "logs/CrashReporter", "installd/Library/Caches", "keybags",
		"preferences/FeatureFlags/Domain", NULL
	};
	for (int i = 0; dirs[i]; i++) {
		char p[512];
		snprintf(p, sizeof(p), "/private/var/%s", dirs[i]);
		mkdir_p(p, 0755);
	}
	chmod("/private/var/tmp", 01777);
	chmod("/private/var/keybags", 0700);

	/* stage493: stage the 52 real iOS 27 system apps hidden behind the
	 * /private/var ramfs into iDroid-style bundle containers. */
	if (vs_loaded) {
		stage(130, "stage493 copy skipped: /private/var restored from var_store");
	} else {
		stage(130, "stage493: mount rootfs-ro and copy staged_system_apps");
		NSString *roStaged = nil;
		int mrc = mount_rootfs_ro(&roStaged);
		if (mrc == 0 && roStaged) {
			snprintf(sm, sizeof(sm), "rootfs-ro mounted; staging from %s", [roStaged UTF8String]);
			stage(131, sm);
			int src = stage_system_apps_from(roStaged);
			snprintf(sm, sizeof(sm), "stagedcopy result=%d", src);
			stage(132, sm);
		} else {
			snprintf(sm, sizeof(sm), "rootfs-ro mount FAILED rc=%d", mrc);
			stage(131, sm);
		}
	}

	/* timezone symlink like iDroid prepareData */
	unlink("/private/var/db/timezone/localtime");
	if (symlink("/usr/share/zoneinfo/UTC", "/private/var/db/timezone/localtime") != 0) {
		fprintf(stderr, "prepfix: localtime symlink failed errno=%d\n", errno);
		fflush(stderr);
	}

	/* xART gigalocker marker named by platform UUID like iDroid ensureDeviceIdentity */
	mkdir_p("/private/xarts", 0755);
	NSString *xartsDir = @"/private/xarts";
	NSArray *xgls = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:xartsDir error:NULL];
	BOOL haveXgl = NO;
	for (NSString *x in xgls) if ([x hasSuffix:@".gl"]) { haveXgl = YES; break; }
	if (!haveXgl) {
		NSString *u = [[[NSUUID UUID] UUIDString] uppercaseString];
		NSString *xp = [xartsDir stringByAppendingPathComponent:[u stringByAppendingString:@".gl"]];
		int xfd = open([xp fileSystemRepresentation], O_CREAT | O_WRONLY, 0644);
		if (xfd >= 0) close(xfd);
		stage(100, "xarts gigalocker marker created");
	} else {
		stage(100, "xarts gigalocker marker exists");
	}

	/* persona manifest: create only when absent */
	NSString *persona = @"/private/var/keybags/persona.kb";
	if (access([persona fileSystemRepresentation], F_OK) != 0) {
		NSDictionary *pd = @{ @"UsePersonaManifestVersion": @1, @"UsePersonaGenerationID": @1,
			@"UserPersonaDictionary": @{} };
		stage(101, write_plist_file(pd, persona) ? "persona.kb created" : "persona.kb create FAILED");
	} else {
		stage(101, "persona.kb exists");
	}

	/* Setup Assistant already done */
	NSString *pbPath = @"/private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist";
	NSMutableDictionary *pb = [NSMutableDictionary dictionaryWithContentsOfFile:pbPath];
	if (!pb) pb = [NSMutableDictionary dictionary];
	if (!pb[@"Language"]) pb[@"Language"] = @"en-US";
	if (!pb[@"Locale"]) pb[@"Locale"] = @"en_US";
	pb[@"SetupDone"] = @YES;
	pb[@"SetupFinishedAllSteps"] = @YES;
	pb[@"SetupState"] = @"SetupUsingAssistant";
	pb[@"SetupVersion"] = @11;
	pb[@"ForceNoBuddy"] = @YES;
	pb[@"SetupLastExit"] = [NSDate dateWithTimeIntervalSince1970:1796083200.0];
	pb[@"setupMigratorVersion"] = @13;
	pb[@"HSA2UpgradeMiniBuddy3Ran"] = @YES;
	pb[@"PaymentMiniBuddy4Ran"] = @YES;
	stage(102, write_plist_file(pb, pbPath) ? "purplebuddy marked SetupDone" : "purplebuddy write FAILED");

	/* managed SpringBoard prefs: skip lock screen + quick home press */
	NSString *sbPath = @"/private/var/Managed Preferences/mobile/com.apple.springboard.plist";
	NSMutableDictionary *sb = [NSMutableDictionary dictionaryWithContentsOfFile:sbPath];
	if (!sb) sb = [NSMutableDictionary dictionary];
	sb[@"SBDontLockEver"] = @YES;
	sb[@"SBDisableHomeButtonDoublePress"] = @YES;
	stage(103, write_plist_file(sb, sbPath) ? "springboard managed prefs written" : "springboard prefs write FAILED");

	/* managed global prefs: 8-bit framebuffer + ARKit plane ML off */
	NSString *gpPath = @"/private/var/Managed Preferences/mobile/.GlobalPreferences.plist";
	NSMutableDictionary *gp = [NSMutableDictionary dictionaryWithContentsOfFile:gpPath];
	if (!gp) gp = [NSMutableDictionary dictionary];
	gp[@"CAEnableDeepFramebuffer"] = @NO;
	gp[@"com.apple.arkit.planeEstimation.mlOnANEDevices"] = @NO;
	stage(104, write_plist_file(gp, gpPath) ? "global managed prefs written" : "global prefs write FAILED");

	/* stage503/504: census of lsd containers; then hand the restored csstore
	 * to every existing lsd container (before stage107 kills lsd). */
	NSMutableSet *pre_kill_lsd = [NSMutableSet set];
	lsd_keys(pre_kill_lsd);
	lsd_dump(@"pre-kill");
	if (vs_loaded) adopt_ls_csstore(nil);

	/* Do NOT move /Applications apps: they are real read-only APFS system
	 * apps and staged_system_apps is now an empty writable dir. Clean only
	 * the empty metadata containers left by stage486's failed rename. */
	int removed = 0;
	if (!vs_loaded) {
		stage(105, "cleanup empty bundle containers");
		removed = cleanup_empty_bundle_containers();
	} else {
		stage(105, "cleanup skipped: persistent var_store restored");
	}
	char m[160];
	snprintf(m, sizeof(m), "removed_empty_containers=%d", removed);
	stage(106, m);

	/* Collect all target pids in one pass BEFORE killing anything; proc_name
	 * on a just-killed lsd blocks in the kernel and hung stage486 here. */
	const char *wants[5] = { "lsd", "installd", "SpringBoard", "containermanagerd", "containermanagerd_system" };
	struct pid_entry targets[24];
	int nt = collect_pids(wants, 5, targets, 24);
	int kl = 0, ki = 0, ks = 0, km = 0;
	pid_t sb_pid = 0;
	for (int i = 0; i < nt; i++) {
		if (!strcmp(targets[i].name, "SpringBoard")) {
			sb_pid = targets[i].pid;
			ks++;
			continue;
		}
		fprintf(stderr, "runmigrator: pre-collected %s pid=%d -> SIGKILL\n", targets[i].name, targets[i].pid);
		kill(targets[i].pid, SIGKILL);
		if (!strcmp(targets[i].name, "lsd")) kl++;
		else if (!strcmp(targets[i].name, "installd")) ki++;
		else km++;
	}
	fflush(stderr);
	snprintf(m, sizeof(m), "collected=%d killed lsd=%d installd=%d mcm=%d sb_pending=%d", nt, kl, ki, km, ks);
	stage(107, m);
	usleep(200000);

	/* clear stale LaunchServices csstore only on a fresh (non-restored) boot;
	 * a restored csstore is what makes later boots skip the cold scan. */
	int deleted = 0;
	if (!vs_loaded) {
		deleted = clear_ls_caches();
	} else {
		stage(109, "LaunchServices csstore kept from var_store");
	}
	snprintf(m, sizeof(m), "ls caches deleted=%d", deleted);
	stage(109, m);

	/* com.apple.migration.plist: exact iDroid markMigrated state */
	stage(110, write_migration_success_plist() ? "migration.plist marked success=true" : "migration.plist write FAILED");

	/* ReplayKit H.264 fallback */
	NSString *rkPath = @"/private/var/preferences/FeatureFlags/Domain/ReplayKit.plist";
	NSMutableDictionary *rk = [NSMutableDictionary dictionaryWithContentsOfFile:rkPath];
	if (!rk) rk = [NSMutableDictionary dictionary];
	if (!rk[@"recordingHEVC"]) rk[@"recordingHEVC"] = @{ @"Enabled": @NO };
	write_plist_file(rk, rkPath);

	/* Kill the pre-collected SpringBoard pid last (no proc scan after kills) */
	int ksrc = -1;
	if (sb_pid > 0) ksrc = kill(sb_pid, SIGKILL);
	snprintf(m, sizeof(m), "killed SpringBoard pid=%d rc=%d", (int)sb_pid, ksrc);
	stage(112, m);

	/* Seed mobileactivationd's Data Ark as soon as MCM creates its system
	 * container (mobileactivationd starts after SpringBoard respawns). */
	stage(113, "waiting for mobileactivationd container to seed data ark");
	BOOL ark_ok = seed_mobileactivation_data_ark(1200);
	snprintf(m, sizeof(m), "mobileactivationd data ark seed %s", ark_ok ? "ok" : "FAILED");
	stage(114, m);

	int fd = open(done, O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (fd >= 0) { write(fd, "done\n", 5); close(fd); }
	stage(120, "prepfix3 complete; lsd/installd/SpringBoard will respawn");
	if (vs_loaded) {
		/* stage507: stage504's post-kill lsd_keys() census hung the migrator
		 * (stage120 was its last log line while lsd[182] came up fine and was
		 * seen idle in its run loop at 369.9s and serving XPC requests at
		 * 489.9s/729.9s).  The pre-kill adopt already put the restored csstore
		 * into this boot's lsd container (7D8ED67C), so skip the post-kill
		 * census entirely and go straight to lsfix after a short logged sleep. */
		fprintf(stderr, "prepfix: stage507 skipping post-kill lsd census; sleep 5\n");
		fflush(stderr);
		sleep(5);
		fprintf(stderr, "prepfix: stage507 sleep done; spawning lsfix now\n");
		fflush(stderr);
	}


	/* Keep this job (and launchd's job slot) alive while an entitled child
	 * waits for lsd and rebuilds the LaunchServices application database. */
	const char *selfpath = "/private/var/local/lib/librootfix9.dylib";
	char *lsargv[4] = { (char *)selfpath, (char *)"--child", (char *)"lsfix", NULL };
	pid_t lsp = 0;
	int lsrc = posix_spawn(&lsp, selfpath, NULL, NULL, lsargv, environ);
	if (lsrc == 0) {
		stage(121, "lsfix child spawned; waiting");
		int lst = 0;
		for (;;) {
			pid_t w = waitpid(lsp, &lst, 0);
			if (w == lsp || (w < 0 && errno != EINTR)) break;
		}
		int ls_ok = WIFEXITED(lst) && WEXITSTATUS(lst) == 0;
		snprintf(m, sizeof(m), "lsfix child finished ok=%d status=0x%x", ls_ok, lst);
		stage(122, m);
		/* Archive already persisted/validated (slot1 gen6); only save again
		 * when lsfix reports springboard registration success. */
		if (ls_ok) {
			stage(123, "saving /private/var to var_store archive (raw flash slots)");
			int sv = run_var_store("save", NULL, 1800, 0, NULL);
			snprintf(m, sizeof(m), "var_store save %s", sv == 0 ? "OK" : "FAILED");
			stage(124, m);
			if (sv == 0) {
				run_var_store("watch", "600", 0, 1, NULL);
				stage(125, "var_store watcher spawned (every 600s)");
			}
		}
	} else {
		char lm[64];
		snprintf(lm, sizeof(lm), "lsfix posix_spawn failed rc=%d", lsrc);
		stage(121, lm);
	}
	return 0;
}

int main(int argc, char **argv)
{
	@autoreleasepool {
		setvbuf(stderr, NULL, _IONBF, 0);
		if (argc > 2 && strcmp(argv[1], "--child") == 0) {
			if (strcmp(argv[2], "dm") == 0) return attempt_datamigration() ? 0 : 1;
			if (strcmp(argv[2], "lsfix") == 0) return lsfix_main();
			return attempt_direct_rebuild() ? 0 : 1;
		}
		/* launchd invokes us with the migrator bundle argument, so do not test argc==1 */
		return run_prepfix();
		g_bundle = argc > 1 ? argv[1] :
			"/System/Library/DataClassMigrators/00LaunchServicesMigrator.migrator";
		g_disp = argc > 2 ? (unsigned)atoi(argv[2]) : 0;
		g_upgrade = argc > 3 ? atoi(argv[3]) != 0 : NO;
		const char *marker = "/private/var/mobile/Library/Caches/runmigrator.done";
		if (access(marker, F_OK) == 0) {
			stage(0, "marker exists");
			return 0;
		}
		int lsd_now = proc_action("lsd", 0);
		if (lsd_now <= 0) {
			char m0[96];
			snprintf(m0, sizeof(m0), "waiting for lsd to start rc=%d", lsd_now);
			stage(0, m0);
			for (int w = 0; w < 90; w++) {
				usleep(1000000);
				lsd_now = proc_action("lsd", 0);
				if (lsd_now > 0) break;
			}
			if (lsd_now <= 0) {
				stage(0, "lsd never appeared; defer");
				return 2;
			}
			usleep(500000);
		}
		fprintf(stderr, "runmigrator: bundle=%s (lsd instances=%d)\n", g_bundle, lsd_now);
		fflush(stderr);
		int purged = purge_ls_db();
		char msg[128];
		snprintf(msg, sizeof(msg), "purged ls db entries=%d errno=%d", purged, errno);
		stage(1, msg);
		int kl = kill_by_comm("lsd");
		snprintf(msg, sizeof(msg), "killed lsd=%d", kl);
		stage(2, msg);
		stage(3, "lsd killed; proceeding without proc re-scan");
		sleep(1);

		int ok = run_with_timeout("datamigration", attempt_datamigration, 20);
		if (!ok) {
			stage(35, "datamigration failed or hung; trying direct LS rebuild");
			ok = run_with_timeout("direct", attempt_direct_rebuild, 20);
		}
		if (ok) {
			stage(60, "MIGRATION SUCCESS");
			int fd = open(marker, O_CREAT | O_WRONLY | O_TRUNC, 0644);
			if (fd >= 0) { write(fd, "done\n", 5); close(fd); }
			int ks = kill_by_comm("SpringBoard");
			snprintf(msg, sizeof(msg), "killed SpringBoard=%d", ks);
			stage(61, msg);
			return 0;
		}
		stage(62, "MIGRATION FAILED");
		return 1;
	}
}
