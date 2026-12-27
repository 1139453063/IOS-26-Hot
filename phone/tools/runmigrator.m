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


static int g_cs_deleted, g_cs_seen, g_cs_err;

static void scan_delete_cs(const char *dir, int depth)
{
	if (depth > 8) return;
	DIR *d = opendir(dir);
	if (!d) {
		fprintf(stderr, "prepfix: opendir %s errno=%d\n", dir, errno);
		fflush(stderr);
		g_cs_err++;
		return;
	}
	struct dirent *de;
	while ((de = readdir(d))) {
		if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
		char p[1024];
		snprintf(p, sizeof(p), "%s/%s", dir, de->d_name);
		struct stat st;
		if (lstat(p, &st) != 0) continue;
		if (S_ISDIR(st.st_mode)) {
			scan_delete_cs(p, depth + 1);
		} else if (strstr(de->d_name, ".csstore")) {
			g_cs_seen++;
			fprintf(stderr, "prepfix: csstore %s\n", p);
			fflush(stderr);
			if (unlink(p) == 0) g_cs_deleted++;
			else { fprintf(stderr, "prepfix: unlink %s failed errno=%d\n", p, errno); fflush(stderr); }
		}
	}
	closedir(d);
}

static int run_prepfix(void)
{
	const char *done = "/private/var/mobile/Library/Caches/sweet-prepfix.done";
	if (access(done, F_OK) == 0) {
		stage(0, "prepfix already done");
		return 0;
	}
	stage(70, "prepfix start (iDroid-style data volume preparation)");
	const char *dirs[] = {
		"tmp", "vm", "boot", "containers/Shared/SystemGroup", "containers/Data/System",
		"containers/Bundle/Application", "mobile/Library/Preferences", "mobile/Library/Caches",
		"mobile/Media", "root/Library/Preferences", "root/Library/Caches", "db/timezone",
		"run/lockdown", "logs/CrashReporter", "installd/Library/Caches", "keybags", NULL
	};
	for (int i = 0; dirs[i]; i++) {
		char p[512];
		snprintf(p, sizeof(p), "/private/var/%s", dirs[i]);
		mkdir(p, 0755);
	}
	chmod("/private/var/tmp", 01777);
	chmod("/private/var/keybags", 0700);

	/* persona manifest: only create when absent, never overwrite an existing user setup */
	const char *persona = "/private/var/keybags/persona.kb";
	if (access(persona, F_OK) != 0) {
		NSDictionary *pd = @{ @"UsePersonaManifestVersion": @1, @"UsePersonaGenerationID": @1,
			@"UserPersonaDictionary": @{} };
		BOOL ok = [pd writeToFile:[NSString stringWithUTF8String:persona] atomically:YES];
		stage(71, ok ? "persona.kb created" : "persona.kb create FAILED");
	} else {
		stage(71, "persona.kb exists");
	}

	/* com.apple.migration.plist: exact state iDroid writes so DataMigrator is skipped */
	const char *migpath = "/private/var/mobile/Library/Preferences/com.apple.migration.plist";
	NSDictionary *old = [NSDictionary dictionaryWithContentsOfFile:[NSString stringWithUTF8String:migpath]];
	fprintf(stderr, "prepfix: old migration plist=%s\n", old ? [[old description] UTF8String] : "(none)");
	fflush(stderr);
	NSDictionary *mig = @{
		@"DMLastMigrationResults": @{ @"buildVersion": @"24C101", @"success": @YES },
		@"DMUserDataDisposition": @{ @"EraseIsRapidReturnToService": @NO,
			@"SyntheticDidUpgrade": @NO, @"buildVersion": @"24C101" },
		@"LastSystemVersion": @"24C101"
	};
	BOOL mok = [mig writeToFile:[NSString stringWithUTF8String:migpath] atomically:YES];
	stage(72, mok ? "migration.plist marked success=true" : "migration.plist write FAILED");

	/* Setup Assistant already done */
	const char *pbpath = "/private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist";
	NSMutableDictionary *pb = [NSMutableDictionary dictionaryWithContentsOfFile:[NSString stringWithUTF8String:pbpath]];
	if (!pb) pb = [NSMutableDictionary dictionary];
	if (!pb[@"Language"]) pb[@"Language"] = @"en-US";
	if (!pb[@"Locale"]) pb[@"Locale"] = @"en_US";
	pb[@"SetupDone"] = @YES;
	pb[@"SetupFinishedAllSteps"] = @YES;
	pb[@"SetupState"] = @"SetupUsingAssistant";
	pb[@"SetupVersion"] = @11;
	pb[@"ForceNoBuddy"] = @YES;
	pb[@"setupMigratorVersion"] = @13;
	pb[@"HSA2UpgradeMiniBuddy3Ran"] = @YES;
	pb[@"PaymentMiniBuddy4Ran"] = @YES;
	BOOL pok = [pb writeToFile:[NSString stringWithUTF8String:pbpath] atomically:YES];
	stage(73, pok ? "purplebuddy marked SetupDone" : "purplebuddy write FAILED");

	/* LaunchServices csstore lives in InternalDaemon / System daemon containers */
	g_cs_deleted = g_cs_seen = g_cs_err = 0;
	scan_delete_cs("/private/var/mobile/Containers/Data/InternalDaemon", 0);
	scan_delete_cs("/private/var/containers/Data/System", 0);
	scan_delete_cs("/private/var/mobile/Library/Caches", 0);
	char m[128];
	snprintf(m, sizeof(m), "csstore seen=%d deleted=%d direrr=%d", g_cs_seen, g_cs_deleted, g_cs_err);
	stage(74, m);

	int fd = open(done, O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (fd >= 0) { write(fd, "done\n", 5); close(fd); }

	/* Let launchd respawn lsd/SpringBoard with the corrected Data volume state */
	int kl = kill_by_comm("lsd");
	snprintf(m, sizeof(m), "killed lsd=%d", kl);
	stage(75, m);
	usleep(800000);
	int ks = kill_by_comm("SpringBoard");
	snprintf(m, sizeof(m), "killed SpringBoard=%d", ks);
	stage(76, m);
	stage(80, "prepfix complete; lsd/SpringBoard will respawn");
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
