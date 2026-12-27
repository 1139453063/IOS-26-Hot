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
#include <stdlib.h>
#include <sys/types.h>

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

#include <sys/wait.h>
#include <spawn.h>
extern char **environ;

@interface LSApplicationWorkspace : NSObject
+ (instancetype)defaultWorkspace;
- (BOOL)_LSPrivateRebuildApplicationDatabasesForSystemApps:(BOOL)s internal:(BOOL)i user:(BOOL)u;
- (void)_LSPrivateNoteMigratorRunning;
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

static int run_prepfix(void)
{
	ensure_staged_dir_real();
	const char *done = "/private/var/mobile/Library/Caches/sweet-prepfix3.done";
	if (access(done, F_OK) == 0) {
		stage(0, "prepfix3 already done (staged dir ensured)");
		return 0;
	}
	stage(100, "prepfix3 start (iDroid data prep, /Applications kept as system apps)");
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

	/* Do NOT move /Applications apps: they are real read-only APFS system
	 * apps and staged_system_apps is now an empty writable dir. Clean only
	 * the empty metadata containers left by stage486's failed rename. */
	stage(105, "cleanup empty bundle containers");
	int removed = cleanup_empty_bundle_containers();
	char m[160];
	snprintf(m, sizeof(m), "removed_empty_containers=%d", removed);
	stage(106, m);

	/* Collect all target pids in one pass BEFORE killing anything; proc_name
	 * on a just-killed lsd blocks in the kernel and hung stage486 here. */
	const char *wants[3] = { "lsd", "installd", "SpringBoard" };
	struct pid_entry targets[16];
	int nt = collect_pids(wants, 3, targets, 16);
	int kl = 0, ki = 0, ks = 0;
	pid_t sb_pid = 0;
	for (int i = 0; i < nt; i++) {
		if (!strcmp(targets[i].name, "lsd")) {
			fprintf(stderr, "runmigrator: pre-collected lsd pid=%d -> SIGKILL\n", targets[i].pid);
			kill(targets[i].pid, SIGKILL);
			kl++;
		} else if (!strcmp(targets[i].name, "installd")) {
			fprintf(stderr, "runmigrator: pre-collected installd pid=%d -> SIGKILL\n", targets[i].pid);
			kill(targets[i].pid, SIGKILL);
			ki++;
		} else if (!strcmp(targets[i].name, "SpringBoard")) {
			sb_pid = targets[i].pid;
			ks++;
		}
	}
	fflush(stderr);
	snprintf(m, sizeof(m), "collected=%d killed lsd=%d installd=%d sb_pending=%d", nt, kl, ki, ks);
	stage(107, m);
	usleep(200000);

	/* clear stale LaunchServices csstore in the exact iDroid parent dirs */
	int deleted = clear_ls_caches();
	snprintf(m, sizeof(m), "ls caches deleted=%d", deleted);
	stage(109, m);

	/* com.apple.migration.plist: exact iDroid markMigrated state */
	NSString *migPath = @"/private/var/mobile/Library/Preferences/com.apple.migration.plist";
	NSDictionary *mig = @{
		@"DMLastMigrationResults": @{ @"buildVersion": @"24C101", @"success": @YES },
		@"DMUserDataDisposition": @{ @"EraseIsRapidReturnToService": @NO,
			@"SyntheticDidUpgrade": @NO, @"buildVersion": @"24C101" },
		@"LastSystemVersion": @"24C101"
	};
	stage(110, write_plist_file(mig, migPath) ? "migration.plist marked success=true" : "migration.plist write FAILED");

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
	return 0;
}

int main(int argc, char **argv)
{
	@autoreleasepool {
		setvbuf(stderr, NULL, _IONBF, 0);
		if (argc > 2 && strcmp(argv[1], "--child") == 0) {
			if (strcmp(argv[2], "dm") == 0) return attempt_datamigration() ? 0 : 1;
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
