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

@interface DataClassMigrator : NSObject
+ (id)dataClassMigratorForBundleAtPath:(NSString *)path;
- (BOOL)performMigration;
- (void)setUserDataDisposition:(unsigned int)d;
- (void)setDidUpgrade:(BOOL)u;
- (void)setContext:(NSDictionary *)c;
@end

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
		stage(1, "dlopen DataMigration");
		void *dm = dlopen("/System/Library/PrivateFrameworks/DataMigration.framework/DataMigration", RTLD_NOW);
		if (!dm) {
			fprintf(stderr, "dlopen DataMigration: %s\n", dlerror());
			fflush(stderr);
			stage(2, dlerror());
			return 1;
		}
		stage(2, "DataMigration loaded");
		Class dcm = NSClassFromString(@"DataClassMigrator");
		stage(3, "DataClassMigrator looked up");
		if (!dcm) {
			stage(3, "DataClassMigrator missing");
			return 1;
		}
		id m = [dcm dataClassMigratorForBundleAtPath:[NSString stringWithUTF8String:bundle]];
		stage(4, m ? "migrator created" : "migrator nil");
		if (!m) {
			fprintf(stderr, "no migrator from %s\n", bundle);
			fflush(stderr);
			return 1;
		}
		[m setUserDataDisposition:argc > 2 ? (unsigned)atoi(argv[2]) : 0];
		[m setDidUpgrade:argc > 3 ? atoi(argv[3]) != 0 : NO];
		stage(5, "calling performMigration");
		BOOL ok = [m performMigration];
		stage(6, ok ? "performMigration OK" : "performMigration NO");
		fprintf(stderr, "performMigration -> %d\n", ok);
		fflush(stderr);
		if (ok) {
			int fd = open(marker, O_CREAT | O_WRONLY | O_TRUNC, 0644);
			if (fd >= 0) { write(fd, "done\n", 5); close(fd); }
		}
		return ok ? 0 : 1;
	}
}
