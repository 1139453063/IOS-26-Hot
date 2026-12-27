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

int main(int argc, char **argv)
{
	@autoreleasepool {
		const char *bundle = argc > 1 ? argv[1] :
			"/System/Library/DataClassMigrators/00LaunchServicesMigrator.migrator";
		const char *marker = "/private/var/mobile/Library/Caches/runmigrator.done";
		if (access(marker, F_OK) == 0) {
			return 0;
		}
		fprintf(stderr, "runmigrator: bundle=%s\n", bundle);
		if (!dlopen("/System/Library/PrivateFrameworks/DataMigration.framework/DataMigration", RTLD_NOW)) {
			fprintf(stderr, "dlopen DataMigration: %s\n", dlerror());
			return 1;
		}
		Class dcm = NSClassFromString(@"DataClassMigrator");
		id m = [dcm dataClassMigratorForBundleAtPath:[NSString stringWithUTF8String:bundle]];
		if (!m) {
			fprintf(stderr, "no migrator from %s\n", argv[1]);
			return 1;
		}
		[m setUserDataDisposition:argc > 2 ? (unsigned)atoi(argv[2]) : 0];
		[m setDidUpgrade:argc > 3 ? atoi(argv[3]) != 0 : NO];
		fprintf(stderr, "running %s\n", [[m description] UTF8String]);
		BOOL ok = [m performMigration];
		fprintf(stderr, "performMigration -> %d\n", ok);
		if (ok) {
			int fd = open(marker, O_CREAT | O_WRONLY | O_TRUNC, 0644);
			if (fd >= 0) { write(fd, "done\n", 5); close(fd); }
		}
		return ok ? 0 : 1;
	}
}
