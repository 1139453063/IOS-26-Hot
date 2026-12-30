/*
 * SPDX-License-Identifier: APSL-2.0
 *
 * libhot_sysfix.dylib: non-intrusive boot & UI responsiveness fixes for
 * containermanagerd and SpringBoard on RMX1931 / SWEET (iOS 16 & iOS 26).
 * Adapted from HackiOS userland/src/inject.c & userland/src/inject_sb.c
 * (https://github.com/oosexgang/hackios-xnu-kernel).
 *
 * Loaded via kern.exec_inject (0200-rmx1931-hackios-peripherals.patch):
 *   - containermanagerd / containermanagerd_system:
 *       * iOS 16 & iOS 26+:
 *           +[MCMUserIdentityCache personasAreSupported] -> NO
 *           Eliminates the 20 x 1 s usermanagerd persona lookup retry stall
 *           and bypasses strict XPC PersonaKernelID propagation checks on
 *           single-volume HFS+ (where containermanagerd proxies system/bundle
 *           containers to containermanagerd_system).
 *       * iOS 26+ (Darwin >= 25):
 *           -[MCMUserIdentity init] creates _defaultUserIdentity with
 *           personaType = 2 (unspecific, isNoSpecificPersona == YES), which
 *           causes legacy/system lookups (mobileactivationd) and container
 *           cache queries (lsd) to fail with MCMError 76 / 115 when
 *           personasAreSupported == NO. In addition, both containermanagerd
 *           (--user-container-mode=fixed, defaultUser=mobile/501) and
 *           containermanagerd_system (--user-container-mode=none, defaultUser=root/0)
 *           have userContainerMode != 2, so userIdentityForClient:error: assigns
 *           defaultUser while userIdentityForPersonalPersonaWithPOSIXUser: uses
 *           client.euid, rejecting cross-UID clients (mobileactivationd uid 0 ->
 *           containermanagerd, lsd uid 501 -> containermanagerd_system) with
 *           MCMError 76. Keep lock_userIdentityForUnspecificPersona as
 *           personaType = 2 while returning defaultUser's personaType = 0
 *           (Personal) identity from defaultUserIdentity,
 *           lock_userIdentityForPersonalPersona, and
 *           userIdentityForPersonalPersonaWithPOSIXUser:.
 *   - backboardd (iOS 26+):
 *       -[CBBacklightNode getBacklightCalibration:] fallback for 625-nit
 *       AppleARMBacklight so _DisplayCreateWithCapabilitiesAndID does not call
 *       __DisplaySliderToLogicalBrightnessInternal before copyMarketingTable
 *       allocates the slider luminance table.
 *   - SpringBoard:
 *       +[XBApplicationSnapshotManifestImpl _outputFormatForSnapshot:] -> JPEG / PNG
 *       Avoids multi-second CPU ASTC (.atx) texture compression when apps go to
 *       background, preventing 10 s scene-update watchdog terminations.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <arpa/inet.h>
#include <dirent.h>
#include <dlfcn.h>
#include <dispatch/dispatch.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <netinet/in.h>
#include <notify.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <unistd.h>

static void
say(const char *format, ...)
{
	char line[256];
	va_list ap;
	int n;

	va_start(ap, format);
	n = vsnprintf(line, sizeof(line), format, ap);
	va_end(ap);
	if (n < 0) {
		return;
	}
	if (n > (int)sizeof(line) - 1) {
		n = (int)sizeof(line) - 1;
	}
	(void)write(2, line, (size_t)n);
}

static int mcm_log_fd = -1;

static void
mcm_logf(const char *format, ...)
{
	struct stat st;
	char buf[384];
	va_list ap;
	int n;

	if (mcm_log_fd < 0) {
		return;
	}
	if (fstat(mcm_log_fd, &st) == 0 && st.st_size < 65536) {
		va_start(ap, format);
		n = vsnprintf(buf, sizeof(buf), format, ap);
		va_end(ap);
		if (n > 0) {
			if (n > (int)sizeof(buf) - 1) {
				n = (int)sizeof(buf) - 1;
			}
			(void)write(mcm_log_fd, buf, (size_t)n);
		}
	}
}

static int
darwin_major(void)
{
	char rel[32];
	size_t len = sizeof(rel) - 1;

	memset(rel, 0, sizeof(rel));
	if (sysctlbyname("kern.osrelease", rel, &len, NULL, 0) != 0) {
		return 0;
	}
	return atoi(rel);
}

/* ---- containermanagerd: +[MCMUserIdentityCache personasAreSupported] ---- */

static BOOL
personas_are_supported(__unused id self, __unused SEL selector)
{
	return NO;
}

/* ---- containermanagerd (iOS 26+): Personal vs Unspecific identity split ---- */

static Class cls_user_identity;
static IMP orig_default_identity;
static IMP orig_persona_id;
static IMP orig_mcm_error_init;
static IMP orig_mcm_error_init_cat;
static SEL sel_default_identity;
static SEL sel_alloc;
static SEL sel_release;
static SEL sel_posix_user;
static SEL sel_home_dir_url;
static SEL sel_kernel_persona_id;
static SEL sel_init_posix;
static SEL sel_utf8_string;
static SEL sel_path_str;
static os_unfair_lock personal_identity_lock = OS_UNFAIR_LOCK_INIT;
static const char personal_identity_key;

static id
cm26_default_identity(id self, __unused SEL selector)
{
	id raw, personal, posix_user, home_url, obj;
	uint32_t kpid;

	if (self == NULL || orig_default_identity == NULL) {
		return NULL;
	}
	raw = ((id (*)(id, SEL))orig_default_identity)(self, sel_default_identity);
	if (raw == NULL || cls_user_identity == NULL) {
		return raw;
	}
	personal = objc_getAssociatedObject(raw, &personal_identity_key);
	if (personal != NULL) {
		return personal;
	}

	os_unfair_lock_lock(&personal_identity_lock);
	personal = objc_getAssociatedObject(raw, &personal_identity_key);
	if (personal == NULL) {
		posix_user = ((id (*)(id, SEL))objc_msgSend)(raw, sel_posix_user);
		home_url = ((id (*)(id, SEL))objc_msgSend)(raw, sel_home_dir_url);
		kpid = ((uint32_t (*)(id, SEL))objc_msgSend)(raw, sel_kernel_persona_id);
		if (posix_user != NULL && home_url != NULL) {
			obj = ((id (*)(id, SEL))objc_msgSend)((id)cls_user_identity, sel_alloc);
			if (obj != NULL) {
				personal = ((id (*)(id, SEL, id, id, id, uint64_t, uint32_t))objc_msgSend)(
				    obj, sel_init_posix, posix_user, home_url, NULL, 0ULL, kpid);
				if (personal != NULL) {
					objc_setAssociatedObject(raw, &personal_identity_key,
					    personal, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
					((void (*)(id, SEL))objc_msgSend)(personal, sel_release);
				}
			}
		}
	}
	os_unfair_lock_unlock(&personal_identity_lock);

	return personal != NULL ? personal : raw;
}

static id
cm26_lock_personal(id self, __unused SEL selector)
{
	return cm26_default_identity(self, sel_default_identity);
}

static id
cm26_personal_with_posix_user(id self, __unused SEL selector, __unused id posix_user)
{
	return cm26_default_identity(self, sel_default_identity);
}

static id
cm26_lock_unspecific(id self, __unused SEL selector)
{
	if (self == NULL || orig_default_identity == NULL) {
		return NULL;
	}
	return ((id (*)(id, SEL))orig_default_identity)(self, sel_default_identity);
}

static id
cm26_persona_id(id self, SEL selector, uint32_t persona_id)
{
	id res = ((id (*)(id, SEL, uint32_t))orig_persona_id)(self, selector, persona_id);

	if (res != NULL) {
		return res;
	}
	return cm26_default_identity(self, sel_default_identity);
}

static const char *
nsstr_cstr(id obj)
{
	if (obj == NULL || sel_utf8_string == NULL) {
		return "-";
	}
	if (class_getInstanceMethod(object_getClass(obj), sel_utf8_string) != NULL) {
		const char *s = ((const char *(*)(id, SEL))objc_msgSend)(obj, sel_utf8_string);
		return s != NULL ? s : "-";
	}
	if (sel_path_str != NULL &&
	    class_getInstanceMethod(object_getClass(obj), sel_path_str) != NULL) {
		id p = ((id (*)(id, SEL))objc_msgSend)(obj, sel_path_str);
		if (p != NULL && class_getInstanceMethod(object_getClass(p), sel_utf8_string) != NULL) {
			const char *s = ((const char *(*)(id, SEL))objc_msgSend)(p, sel_utf8_string);
			return s != NULL ? s : "-";
		}
	}
	return "?";
}

static id
cm26_error_init(id self, SEL selector, uint64_t type, uint64_t category,
    id path, int posix_errno)
{
	id res = ((id (*)(id, SEL, uint64_t, uint64_t, id, int))orig_mcm_error_init)(
	    self, selector, type, category, path, posix_errno);

	if (res != NULL && type > 1) {
		mcm_logf("%s[%d]: MCMError type=%llu cat=%llu errno=%d path=%s\n",
		    getprogname(), (int)getpid(),
		    (unsigned long long)type, (unsigned long long)category,
		    posix_errno, nsstr_cstr(path));
	}
	return res;
}

static id
cm26_error_init_cat(id self, SEL selector, uint64_t type, uint64_t category)
{
	id res = ((id (*)(id, SEL, uint64_t, uint64_t))orig_mcm_error_init_cat)(
	    self, selector, type, category);

	if (res != NULL && type > 1) {
		mcm_logf("%s[%d]: MCMError type=%llu cat=%llu\n",
		    getprogname(), (int)getpid(),
		    (unsigned long long)type, (unsigned long long)category);
	}
	return res;
}

/*
 * iOS 26+ HFS+ APFS-fsctl & POSIX.1e extended-ACL bypasses:
 *   - -[MCMFileHandle registerAppContainerForProtectionWithError:] calls APFS
 *     container-protection fsctl and only accepts 0 or EEXIST (not ENOTSUP),
 *     causing -[MCMContainerFactory _createContainerForContainerIdentity:error:]
 *     to roll back and delete every newly created container on HFS+.
 *   - -[MCMFileHandle checkAppContainerProtection:error:] fails with ENOTSUP
 *     (MCMError 144 / 161) and discards queried containers on HFS+.
 *   - -[MCMFileManager enableFastDiskUsageForURL:error:] calls APFSIOC_DIR_STATS_OP
 *     (0xc1104a71), failing with ENOTSUP on HFS+.
 *   - System (class 12) and SystemGroup (class 13) containers call
 *     -[MCMFileManager setTopLevelSystemContainerACLAtURL:error:] (acl_set_link_np)
 *     which fails with ENOTSUP on HFS+ and rolls back every staged system/group
 *     container. In addition, MCMContainerPath sets schemaPOSIXMode = 0000 and
 *     schemaPOSIXOwner = nobody (-2) when systemContainerMode == 1, relying on
 *     inherited APFS ACLs for multi-UID access (lsd uid=501, mobileactivationd
 *     uid=0, installd uid=33). Bypass the unsupported POSIX.1e ACL setters and
 *     assign 0777 + container owner on System/SystemGroup paths so HFS+ UNIX DAC
 *     matches Apple's inherited system-container ACL semantics under Seatbelt.
 */
static IMP orig_root_posix_mode;
static IMP orig_data_posix_mode;
static IMP orig_schema_posix_mode;
static IMP orig_subdir_posix_owner;
static IMP orig_create_dir;
static SEL sel_container_class;

#ifndef DT_DIR
#define DT_DIR 4
#endif

static void
chmod_sys_dirs_recursive(const char *path, int depth)
{
	DIR *dir;
	struct dirent *de;
	char sub[1024];
	int n;

	if (path == NULL || path[0] != '/' || depth > 4) {
		return;
	}
	(void)chmod(path, 0777);
	if (depth == 4) {
		return;
	}
	dir = opendir(path);
	if (dir == NULL) {
		return;
	}
	while ((de = readdir(dir)) != NULL) {
		if (de->d_type != DT_DIR) {
			continue;
		}
		if (strcmp(de->d_name, ".") == 0 ||
		    strcmp(de->d_name, "..") == 0 ||
		    strcmp(de->d_name, "DiagnosticReports") == 0 ||
		    strcmp(de->d_name, "MemoryLimitViolations") == 0) {
			continue;
		}
		n = snprintf(sub, sizeof(sub), "%s/%s", path, de->d_name);
		if (n > 0 && n < (int)sizeof(sub)) {
			chmod_sys_dirs_recursive(sub, depth + 1);
		}
	}
	(void)closedir(dir);
}

static void
repair_existing_sys_containers(void)
{
	static const char *const roots[] = {
		"/private/var/containers/Data/System",
		"/private/var/containers/Shared/SystemGroup",
	};
	DIR *dir;
	struct dirent *de;
	char sub[1024];
	size_t i;
	int n;

	for (i = 0; i < sizeof(roots) / sizeof(roots[0]); i++) {
		dir = opendir(roots[i]);
		if (dir == NULL) {
			continue;
		}
		while ((de = readdir(dir)) != NULL) {
			if (de->d_type != DT_DIR ||
			    strcmp(de->d_name, ".") == 0 ||
			    strcmp(de->d_name, "..") == 0) {
				continue;
			}
			n = snprintf(sub, sizeof(sub), "%s/%s", roots[i], de->d_name);
			if (n > 0 && n < (int)sizeof(sub)) {
				chmod_sys_dirs_recursive(sub, 0);
			}
		}
		(void)closedir(dir);
	}
}

static BOOL
cm26_register_protection(__unused id self, __unused SEL selector, __unused id *out_error)
{
	return YES;
}

static BOOL
cm26_check_protection(__unused id self, __unused SEL selector,
    BOOL *out_protected, __unused id *out_error)
{
	if (out_protected != NULL) {
		*out_protected = YES;
	}
	return YES;
}

static BOOL
cm26_enable_fast_disk_usage(__unused id self, __unused SEL selector,
    __unused id url, __unused id *out_error)
{
	return YES;
}

static BOOL
cm26_set_top_level_sys_acl(__unused id self, __unused SEL selector,
    id url, __unused id *out_error)
{
	const char *p = nsstr_cstr(url);

	if (p != NULL && p[0] == '/') {
		chmod_sys_dirs_recursive(p, 0);
	}
	return YES;
}

static BOOL
cm26_std_sys_acl(__unused id self, __unused SEL selector,
    id url, __unused id *out_error)
{
	const char *p = nsstr_cstr(url);

	if (p != NULL && p[0] == '/') {
		chmod_sys_dirs_recursive(p, 0);
	}
	return YES;
}

static BOOL
cm26_url_acl_noop(__unused id self, __unused SEL selector,
    __unused id url, __unused id *out_error)
{
	return YES;
}

static BOOL
cm26_standardize_acl_noop(__unused id self, __unused SEL selector,
    id url, BOOL is_sys, __unused id *out_error)
{
	const char *p;

	if (is_sys) {
		p = nsstr_cstr(url);
		if (p != NULL && p[0] == '/') {
			chmod_sys_dirs_recursive(p, 0);
		}
	}
	return YES;
}

static BOOL
cm26_create_dir(id self, SEL selector, id url, BOOL with_inter, uint16_t mode,
    id owner, int dp_class, void *fs_node, id *out_error)
{
	BOOL ok;
	const char *p;

	ok = ((BOOL (*)(id, SEL, id, BOOL, uint16_t, id, int, void *, id *))orig_create_dir)(
	    self, selector, url, with_inter, mode, owner, dp_class, fs_node, out_error);
	if (ok && (mode & 0777) == 0777) {
		p = nsstr_cstr(url);
		if (p != NULL && p[0] == '/') {
			(void)chmod(p, 0777);
		}
	}
	return ok;
}

static BOOL
cm26_fix_acl_on_fd(__unused id self, __unused SEL selector,
    __unused int fd, __unused void *rem_fsec, __unused void *dd_fsec,
    __unused const char *dd_text, __unused const char *path,
    __unused id *out_error)
{
	return YES;
}

static bool
cm26_is_system_or_group_path(id self)
{
	uint64_t ccls;

	if (self == NULL || sel_container_class == NULL) {
		return false;
	}
	ccls = ((uint64_t (*)(id, SEL))objc_msgSend)(self, sel_container_class);
	return (ccls & ~1ULL) == 12ULL;
}

static uint16_t
cm26_root_posix_mode(id self, SEL selector)
{
	if (cm26_is_system_or_group_path(self)) {
		return 0777;
	}
	return orig_root_posix_mode != NULL ?
	    ((uint16_t (*)(id, SEL))orig_root_posix_mode)(self, selector) : 0755;
}

static uint16_t
cm26_data_posix_mode(id self, SEL selector)
{
	if (cm26_is_system_or_group_path(self)) {
		return 0777;
	}
	return orig_data_posix_mode != NULL ?
	    ((uint16_t (*)(id, SEL))orig_data_posix_mode)(self, selector) : 0755;
}

static uint16_t
cm26_schema_posix_mode(id self, SEL selector)
{
	if (cm26_is_system_or_group_path(self)) {
		return 0777;
	}
	return orig_schema_posix_mode != NULL ?
	    ((uint16_t (*)(id, SEL))orig_schema_posix_mode)(self, selector) : 0755;
}

static id
cm26_subdir_posix_owner(id self, SEL selector, uint64_t container_class, id user)
{
	if ((container_class & ~1ULL) == 12ULL && user != NULL) {
		return user;
	}
	return orig_subdir_posix_owner != NULL ?
	    ((id (*)(id, SEL, uint64_t, id))orig_subdir_posix_owner)(
	        self, selector, container_class, user) : user;
}

static bool cm_hooked;

static void
cm_image_added(__unused const struct mach_header *header, __unused intptr_t slide)
{
	Class cls, fh_cls, fm_cls, cp_cls, err_cls;
	Method m;
	int dmaj;

	if (cm_hooked || (cls = objc_getClass("MCMUserIdentityCache")) == NULL) {
		return;
	}
	cm_hooked = true;
	dmaj = darwin_major();

	m = class_getClassMethod(cls, sel_registerName("personasAreSupported"));
	if (m != NULL) {
		method_setImplementation(m, (IMP)personas_are_supported);
		say("hot: %s: +[MCMUserIdentityCache personasAreSupported] -> NO\n",
		    getprogname());
	}
	if (dmaj < 25) {
		return;
	}
	if (mcm_log_fd < 0) {
		mcm_log_fd = open("/private/var/local/mcm.log",
		    O_WRONLY | O_APPEND | O_CLOEXEC);
	}

	cls_user_identity = objc_getClass("MCMUserIdentity");
	sel_default_identity = sel_registerName("defaultUserIdentity");
	sel_alloc = sel_registerName("alloc");
	sel_release = sel_registerName("release");
	sel_posix_user = sel_registerName("posixUser");
	sel_home_dir_url = sel_registerName("homeDirectoryURL");
	sel_kernel_persona_id = sel_registerName("kernelPersonaID");
	sel_init_posix = sel_registerName(
	    "initWithPOSIXUser:homeDirectoryURL:personaUniqueString:personaType:kernelPersonaID:");
	sel_utf8_string = sel_registerName("UTF8String");
	sel_path_str = sel_registerName("path");
	sel_container_class = sel_registerName("containerClass");

	m = class_getInstanceMethod(cls, sel_default_identity);
	if (m != NULL) {
		orig_default_identity = method_setImplementation(m, (IMP)cm26_default_identity);
	}
	m = class_getInstanceMethod(cls, sel_registerName("lock_userIdentityForPersonalPersona"));
	if (m != NULL) {
		(void)method_setImplementation(m, (IMP)cm26_lock_personal);
	}
	m = class_getInstanceMethod(cls,
	    sel_registerName("userIdentityForPersonalPersonaWithPOSIXUser:"));
	if (m != NULL) {
		(void)method_setImplementation(m, (IMP)cm26_personal_with_posix_user);
	}
	m = class_getInstanceMethod(cls, sel_registerName("lock_userIdentityForUnspecificPersona"));
	if (m != NULL) {
		(void)method_setImplementation(m, (IMP)cm26_lock_unspecific);
	}
	m = class_getInstanceMethod(cls, sel_registerName("userIdentityWithPersonaID:"));
	if (m != NULL) {
		orig_persona_id = method_setImplementation(m, (IMP)cm26_persona_id);
	}

	fh_cls = objc_getClass("MCMFileHandle");
	if (fh_cls != NULL) {
		m = class_getInstanceMethod(fh_cls,
		    sel_registerName("registerAppContainerForProtectionWithError:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_register_protection);
		}
		m = class_getInstanceMethod(fh_cls,
		    sel_registerName("checkAppContainerProtection:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_check_protection);
		}
	}
	fm_cls = objc_getClass("MCMFileManager");
	if (fm_cls != NULL) {
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("enableFastDiskUsageForURL:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_enable_fast_disk_usage);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("setTopLevelSystemContainerACLAtURL:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_set_top_level_sys_acl);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("standardizeACLsForSystemContainerAtURL:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_std_sys_acl);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("standardizeACLsAtURL:isSystemContainer:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_standardize_acl_noop);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("standardizeAllSystemContainerACLsAtURL:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_std_sys_acl);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("stripACLFromURL:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_url_acl_noop);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("_fixACLOnFD:removeACLFilesec:denyDeleteFilesec:denyDeleteText:path:error:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)cm26_fix_acl_on_fd);
		}
		m = class_getInstanceMethod(fm_cls,
		    sel_registerName("createDirectoryAtURL:withIntermediateDirectories:mode:owner:dataProtectionClass:fsNode:error:"));
		if (m != NULL) {
			orig_create_dir = method_setImplementation(m, (IMP)cm26_create_dir);
		}
	}
	if (geteuid() == 0) {
		repair_existing_sys_containers();
	}
	cp_cls = objc_getClass("MCMContainerPath");
	if (cp_cls != NULL) {
		m = class_getInstanceMethod(cp_cls, sel_registerName("rootPOSIXMode"));
		if (m != NULL) {
			orig_root_posix_mode = method_setImplementation(m,
			    (IMP)cm26_root_posix_mode);
		}
		m = class_getInstanceMethod(cp_cls, sel_registerName("dataPOSIXMode"));
		if (m != NULL) {
			orig_data_posix_mode = method_setImplementation(m,
			    (IMP)cm26_data_posix_mode);
		}
		m = class_getInstanceMethod(cp_cls, sel_registerName("schemaPOSIXMode"));
		if (m != NULL) {
			orig_schema_posix_mode = method_setImplementation(m,
			    (IMP)cm26_schema_posix_mode);
		}
		m = class_getClassMethod(cp_cls,
		    sel_registerName("_posixOwnerForContainerSubdirectories:user:"));
		if (m != NULL) {
			orig_subdir_posix_owner = method_setImplementation(m,
			    (IMP)cm26_subdir_posix_owner);
		}
	}

	err_cls = objc_getClass("MCMError");
	if (err_cls != NULL) {
		m = class_getInstanceMethod(err_cls,
		    sel_registerName("initWithErrorType:category:path:POSIXerrno:"));
		if (m != NULL) {
			orig_mcm_error_init = method_setImplementation(m, (IMP)cm26_error_init);
		}
		m = class_getInstanceMethod(err_cls,
		    sel_registerName("initWithErrorType:category:"));
		if (m != NULL) {
			orig_mcm_error_init_cat = method_setImplementation(m,
			    (IMP)cm26_error_init_cat);
		}
	}
	mcm_logf("hot: %s[%d]: hooked MCMUserIdentityCache + HFS+ protection + ACLs (darwin=%d uid=%u)\n",
	    getprogname(), (int)getpid(), dmaj, (unsigned)geteuid());
	say("hot: %s: MCMUserIdentityCache + HFS+ protection & ACL hooks installed\n",
	    getprogname());
}

/* ---- SpringBoard & backboardd: selective CABackdropLayer live capture bypass ----
 *
 * Disables ONLY live per-frame CABackdropLayer framebuffer readback/blur in
 * backboardd and SpringBoard while keeping 100% of pre-baked IconServices 3D
 * Liquid Glass app icons, translucent pill chrome, specular borders, and spring
 * animations (NOT Accessibility "Reduce Transparency").
 * Touch /private/var/local/live-glass (or /var/local/live-glass) to re-enable
 * live dynamic refraction within 5 s without restarting or reflashing.
 */
static IMP orig_cabd_is_enabled;
static IMP orig_cabd_set_enabled;
static IMP orig_cabd_init;
static SEL sel_cabd_set_enabled;
static bool cabd_hooked;

static bool
hot_live_glass_enabled(void)
{
	static int cached = -1;
	static time_t last_chk = 0;
	struct timeval tv;

	(void)gettimeofday(&tv, NULL);
	if (cached < 0 || (tv.tv_sec - last_chk) >= 5) {
		last_chk = tv.tv_sec;
		cached = (access("/private/var/local/live-glass", F_OK) == 0 ||
		    access("/var/local/live-glass", F_OK) == 0) ? 1 : 0;
	}
	return cached != 0;
}

static BOOL
hot_cabd_is_enabled(id self, SEL selector)
{
	if (hot_live_glass_enabled() && orig_cabd_is_enabled != NULL) {
		return ((BOOL (*)(id, SEL))orig_cabd_is_enabled)(self, selector);
	}
	return NO;
}

static void
hot_cabd_set_enabled(id self, SEL selector, BOOL enabled)
{
	if (orig_cabd_set_enabled == NULL) {
		return;
	}
	((void (*)(id, SEL, BOOL))orig_cabd_set_enabled)(self, selector,
	    hot_live_glass_enabled() ? enabled : NO);
}

static id
hot_cabd_init(id self, SEL selector)
{
	id res = orig_cabd_init != NULL ?
	    ((id (*)(id, SEL))orig_cabd_init)(self, selector) : self;
	if (res != NULL && !hot_live_glass_enabled() &&
	    orig_cabd_set_enabled != NULL && sel_cabd_set_enabled != NULL) {
		((void (*)(id, SEL, BOOL))orig_cabd_set_enabled)(res,
		    sel_cabd_set_enabled, NO);
	}
	return res;
}

static void
hot_try_hook_backdrop_layer(const char *who)
{
	Class cls;
	Method m;

	if (cabd_hooked || (cls = objc_getClass("CABackdropLayer")) == NULL) {
		return;
	}
	cabd_hooked = true;
	sel_cabd_set_enabled = sel_registerName("setEnabled:");
	m = class_getInstanceMethod(cls, sel_registerName("isEnabled"));
	if (m != NULL) {
		orig_cabd_is_enabled = method_setImplementation(m, (IMP)hot_cabd_is_enabled);
	}
	m = class_getInstanceMethod(cls, sel_cabd_set_enabled);
	if (m != NULL) {
		orig_cabd_set_enabled = method_setImplementation(m, (IMP)hot_cabd_set_enabled);
	}
	m = class_getInstanceMethod(cls, sel_registerName("init"));
	if (m != NULL) {
		orig_cabd_init = method_setImplementation(m, (IMP)hot_cabd_init);
	}
	say("hot: %s: CABackdropLayer live capture bypass active (/var/local/live-glass re-enables)\n",
	    who);
}

/* ---- SpringBoard: snapshot format & iOS 26+ CloudConfiguration bypass ---- */

#define SNAPSHOT_FORMAT_PNG  0L
#define SNAPSHOT_FORMAT_JPEG 3L

static long
snapshot_output_format(__unused id self, __unused SEL selector, id snapshot)
{
	SEL opaque = sel_registerName("isImageOpaque");

	if (snapshot != NULL &&
	    class_getInstanceMethod(object_getClass(snapshot), opaque) != NULL &&
	    ((BOOL (*)(id, SEL))objc_msgSend)(snapshot, opaque)) {
		return SNAPSHOT_FORMAT_JPEG;
	}
	return SNAPSHOT_FORMAT_PNG;
}

static BOOL
sb26_return_no(__unused id self, __unused SEL selector)
{
	return NO;
}

/* ---- SpringBoard: ios-hyper backlight power, BLSH completion and idle timer ----
 *
 * Darwin 27's BLSHOSDisplayInterface asks for a display mode transition and waits
 * for didCompleteTransitionToDisplayMode:withError:.  The sweet panel has no
 * backlight driver to answer, so the BacklightServices watchdog kills SpringBoard
 * and the screen stays black.  Complete the transition after its ramp, and drive
 * the kernel's hw.backlight.power from the mode name (Off -> 0, Dim -> 2, else 1).
 * Also drop the telephony manager's once-a-second idle-timer reset (CommCenter is
 * absent), so Auto-Lock actually expires.  Port of ios-hyper inject_backlight.c.
 */
typedef void (*sbbl_transition_fn)(id, SEL, long long, double, id);
typedef void (*sbbl_complete_fn)(id, SEL, long long, id);
typedef CFStringRef (*sbbl_mode_name_fn)(long long);

static sbbl_transition_fn sbbl_original_transition;
static sbbl_mode_name_fn sbbl_mode_name;
static SEL sbbl_complete_sel;
static bool sbbl_mode_is_32;
static bool sbbl_trace;
static volatile long sbbl_transitions;
static unsigned long sbbl_logs;

static bool
sbbl_types_of(Method m, char *out, size_t size)
{
	const char *t = method_getTypeEncoding(m);
	size_t n = 0;

	if (t == NULL) {
		return false;
	}
	for (; *t != '\0' && n + 1 < size; t++) {
		if (*t < '0' || *t > '9') {
			out[n++] = *t;
		}
	}
	out[n] = '\0';
	return true;
}

static bool
sbbl_is_integer(char c)
{
	return c == 'q' || c == 'Q' || c == 'i' || c == 'I';
}

static void
sbbl_set_power(int power)
{
	(void)sysctlbyname("hw.backlight.power", NULL, NULL, &power, sizeof(power));
}

static int
sbbl_power_for(long long mode)
{
	char name[64] = "";
	CFStringRef text = sbbl_mode_name ? sbbl_mode_name(mode) : NULL;
	int power = -1;

	if (text != NULL && CFGetTypeID(text) == CFStringGetTypeID()) {
		CFStringGetCString(text, name, sizeof(name), kCFStringEncodingUTF8);
		power = strstr(name, "Off") != NULL ? 0 : strstr(name, "Dim") != NULL ? 2 : 1;
	}
	if (sbbl_trace && sbbl_logs++ < 200) {
		say("hot: SpringBoard: display mode %lld (%s): panel %s\n", mode, name[0] ? name : "?",
		    power == 0 ? "dark" : power == 2 ? "dimmed" : power == 1 ? "lit" : "left alone");
	}
	return power;
}

static struct {
	id interface;
	long long mode;
	long number;
} sbbl_pending;
static long sbbl_begun;

static void
sbbl_complete(id interface, long long mode)
{
	((sbbl_complete_fn)objc_msgSend)(interface, sbbl_complete_sel, mode, nil);
	CFRelease((CFTypeRef)interface);
}

static void
sbbl_complete_pending(void)
{
	id interface = sbbl_pending.interface;

	if (sbbl_pending.number == 0) {
		return;
	}
	sbbl_pending.number = 0;
	sbbl_pending.interface = nil;
	sbbl_complete(interface, sbbl_pending.mode);
}

static void
sbbl_transition(id self, SEL selector, long long mode, double duration, id curve_changed)
{
	int power;
	long mine;

	if (sbbl_mode_is_32) {
		mode = (int)mode;
	}
	power = sbbl_power_for(mode);
	mine = __atomic_add_fetch(&sbbl_transitions, 1, __ATOMIC_SEQ_CST);
	if (power > 0) {
		sbbl_set_power(power);
	}
	sbbl_original_transition(self, selector, mode, duration, curve_changed);
	CFRetain((CFTypeRef)self);
	dispatch_async(dispatch_get_main_queue(), ^{
		if (mine < sbbl_begun) {
			sbbl_complete(self, mode);
			return;
		}
		sbbl_begun = mine;
		sbbl_complete_pending();
		sbbl_pending.interface = self;
		sbbl_pending.mode = mode;
		sbbl_pending.number = mine;
	});
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(duration * 1e9)),
	    dispatch_get_main_queue(), ^{
		if (sbbl_pending.number != mine) {
			return;
		}
		if (power == 0 && __atomic_load_n(&sbbl_transitions, __ATOMIC_SEQ_CST) == mine) {
			sbbl_set_power(0);
		}
		sbbl_complete_pending();
	});
}

static void
sbbl_try_mode_name(void)
{
	static const char *const names[] = {
		"NSStringFromBLSBacklightDisplayMode", "NSStringFromBLSDisplayMode",
		"NSStringFromBLSHDisplayMode", "BLSBacklightDisplayModeDescription",
	};
	unsigned i;

	if (sbbl_mode_name != NULL) {
		return;
	}
	for (i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		sbbl_mode_name = (sbbl_mode_name_fn)dlsym(RTLD_DEFAULT, names[i]);
		if (sbbl_mode_name != NULL) {
			say("hot: SpringBoard: display mode names from %s\n", names[i]);
			return;
		}
	}
}

static void
sbbl_try_display(void)
{
	static bool hooked;
	Class interface;
	SEL transition_sel;
	Method m, done;
	char types[32] = "?", done_types[32] = "?";

	if (hooked) {
		return;
	}
	sbbl_try_mode_name();
	interface = objc_getClass("BLSHOSDisplayInterface");
	transition_sel = sel_registerName("transitionToDisplayMode:withDuration:didChangeAlwaysOnBrightnessCurve:");
	m = interface ? class_getInstanceMethod(interface, transition_sel) : NULL;
	sbbl_complete_sel = sel_registerName("didCompleteTransitionToDisplayMode:withError:");
	done = interface ? class_getInstanceMethod(interface, sbbl_complete_sel) : NULL;
	if (m == NULL || done == NULL) {
		return;
	}
	if (!sbbl_types_of(m, types, sizeof(types)) || !sbbl_types_of(done, done_types, sizeof(done_types)) ||
	    strcmp(types + 4, "d@?") != 0 || strncmp(types, "v@:", 3) != 0 || !sbbl_is_integer(types[3]) ||
	    strlen(done_types) != 5 || strncmp(done_types, "v@:", 3) != 0 ||
	    !sbbl_is_integer(done_types[3]) || done_types[4] != '@') {
		say("hot: SpringBoard: BLSH display methods %s / %s; left alone\n", types, done_types);
		hooked = true;
		return;
	}
	sbbl_mode_is_32 = types[3] == 'i' || types[3] == 'I';
	sbbl_original_transition = (sbbl_transition_fn)method_getImplementation(m);
	method_setImplementation(m, (IMP)sbbl_transition);
	hooked = true;
	say("hot: SpringBoard: BLSH display transitions complete (%s); hw.backlight.power follows mode\n", types);
}

/* ---- SpringBoard: idle timer resets from the absent telephony manager -------- */

static unsigned sbbl_telephony_depth;
static id sbbl_telephony;
static unsigned sbbl_passed, sbbl_dropped;
static bool sbbl_update_hooked, sbbl_reset_reason_hooked, sbbl_reset_source_hooked;
static bool sbbl_reset_ideal_hooked, sbbl_expire_hooked, sbbl_idle_log_started;
static void (*sbbl_orig_update)(id, SEL);
static void (*sbbl_orig_reset_reason)(id, SEL, id);
static void (*sbbl_orig_reset_source)(id, SEL, id, id);
static void (*sbbl_orig_reset_ideal)(id, SEL, double, id);
static void (*sbbl_orig_expire)(id, SEL, id);

static bool
sbbl_call_exists(id manager)
{
	SEL count = sel_registerName("callCount"), in = sel_registerName("incomingCallExists"),
	    out = sel_registerName("outgoingCallExists");

	if (manager == nil) {
		return true;
	}
	if (class_respondsToSelector(object_getClass(manager), count) &&
	    ((unsigned long long (*)(id, SEL))objc_msgSend)(manager, count) > 0) {
		return true;
	}
	if (class_respondsToSelector(object_getClass(manager), in) &&
	    ((bool (*)(id, SEL))objc_msgSend)(manager, in)) {
		return true;
	}
	if (class_respondsToSelector(object_getClass(manager), out) &&
	    ((bool (*)(id, SEL))objc_msgSend)(manager, out)) {
		return true;
	}
	return false;
}

static void
sbbl_say_reason(const char *what, id reason)
{
	char line[300], text[160] = "?";
	CFStringRef d = reason != nil ? CFCopyDescription((CFTypeRef)reason) : NULL;

	if (d != NULL) {
		CFStringGetCString(d, text, sizeof(text), kCFStringEncodingUTF8);
		CFRelease(d);
	}
	snprintf(line, sizeof(line), "hot: SpringBoard: idle timer %s (reason %s)\n", what, text);
	say("%s", line);
}

static bool
sbbl_reset_allowed(id reason)
{
	if (sbbl_telephony_depth > 0 && pthread_main_np() && !sbbl_call_exists(sbbl_telephony)) {
		if (sbbl_dropped++ < 3) {
			sbbl_say_reason("reset from telephony refresh DROPPED (no call)", reason);
		}
		return false;
	}
	if (sbbl_passed++ < 8) {
		sbbl_say_reason("reset passed", reason);
	}
	return true;
}

static void
sbbl_my_update(id self, SEL _cmd)
{
	sbbl_telephony = self;
	sbbl_telephony_depth++;
	sbbl_orig_update(self, _cmd);
	sbbl_telephony_depth--;
}

static void
sbbl_my_reset_reason(id self, SEL _cmd, id reason)
{
	if (sbbl_reset_allowed(reason)) {
		sbbl_orig_reset_reason(self, _cmd, reason);
	}
}

static void
sbbl_my_reset_source(id self, SEL _cmd, id source, id reason)
{
	if (sbbl_reset_allowed(reason)) {
		sbbl_orig_reset_source(self, _cmd, source, reason);
	}
}

static void
sbbl_my_reset_ideal(id self, SEL _cmd, double at_least, id reason)
{
	if (sbbl_reset_allowed(reason)) {
		sbbl_orig_reset_ideal(self, _cmd, at_least, reason);
	}
}

static void
sbbl_my_expire(id self, SEL _cmd, id timer)
{
	say("hot: SpringBoard: idle timer ran out: Auto-Lock\n");
	sbbl_orig_expire(self, _cmd, timer);
}

static bool
sbbl_hook_typed(const char *cls_name, const char *name, const char *want, IMP mine, IMP *orig)
{
	Class c = objc_getClass(cls_name);
	Method m = c ? class_getInstanceMethod(c, sel_registerName(name)) : NULL;
	char types[48] = "?";

	if (m == NULL || !sbbl_types_of(m, types, sizeof(types)) || strcmp(types, want) != 0) {
		return false;
	}
	*orig = method_getImplementation(m);
	method_setImplementation(m, mine);
	return true;
}

static void
sbbl_try_idle_hooks(void)
{
	if (!sbbl_update_hooked &&
	    sbbl_hook_typed("SBTelephonyManager", "updateSpringBoard", "v@:", (IMP)sbbl_my_update, (IMP *)&sbbl_orig_update)) {
		sbbl_update_hooked = true;
		say("hot: SpringBoard: SBTelephonyManager updateSpringBoard hooked\n");
	}
	if (!sbbl_reset_reason_hooked &&
	    sbbl_hook_typed("SBIdleTimerGlobalCoordinator", "resetIdleTimerForReason:", "v@:@",
	    (IMP)sbbl_my_reset_reason, (IMP *)&sbbl_orig_reset_reason)) {
		sbbl_reset_reason_hooked = true;
	}
	if (!sbbl_reset_source_hooked &&
	    sbbl_hook_typed("SBIdleTimerGlobalCoordinator", "resetIdleTimerIfNonConsecutiveSource:forReason:", "v@:@@",
	    (IMP)sbbl_my_reset_source, (IMP *)&sbbl_orig_reset_source)) {
		sbbl_reset_source_hooked = true;
	}
	if (!sbbl_reset_ideal_hooked &&
	    sbbl_hook_typed("SBIdleTimerGlobalCoordinator", "resetIdleTimerIfCurrentIdealDurationAtLeast:forReason:", "v@:d@",
	    (IMP)sbbl_my_reset_ideal, (IMP *)&sbbl_orig_reset_ideal)) {
		sbbl_reset_ideal_hooked = true;
	}
	if (!sbbl_expire_hooked &&
	    sbbl_hook_typed("SBIdleTimerPolicyAggregator", "idleTimerDidExpire:", "v@:@",
	    (IMP)sbbl_my_expire, (IMP *)&sbbl_orig_expire)) {
		sbbl_expire_hooked = true;
	}
	if (sbbl_update_hooked && !sbbl_idle_log_started) {
		dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
		sbbl_idle_log_started = true;
		say("hot: SpringBoard: idle timer resets from telephony refresh dropped while no call\n");
		if (t != NULL) {
			dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC), 60 * NSEC_PER_SEC, NSEC_PER_SEC);
			dispatch_source_set_event_handler(t, ^{
				static unsigned minutes;
				if (minutes++ < 30) {
					say("hot: SpringBoard: idle timer resets: %u passed, %u dropped (telephony)\n",
					    sbbl_passed, sbbl_dropped);
				}
			});
			dispatch_resume(t);
		}
	}
}

static void
sbbl_trace_init(void)
{
	static bool read;
	char arguments[1024];
	size_t size = sizeof(arguments);

	if (read) {
		return;
	}
	read = true;
	if (sysctlbyname("kern.bootargs", arguments, &size, NULL, 0) == 0) {
		arguments[sizeof(arguments) - 1] = '\0';
		sbbl_trace = strstr(arguments, "bl_trace=1") != NULL;
	}
}

static void
sbbl_init(void)
{
	sbbl_trace_init();
	sbbl_try_display();
	sbbl_try_idle_hooks();
}

static bool sb_xb_hooked;
static bool sb_mc_hooked;
static bool sb_rc_hooked;

static void
sb_image_added(__unused const struct mach_header *header, __unused intptr_t slide)
{
	Class cls;
	Method method;

	hot_try_hook_backdrop_layer("SpringBoard");
	sbbl_init();

	if (!sb_xb_hooked &&
	    (cls = objc_getClass("XBApplicationSnapshotManifestImpl")) != NULL) {
		sb_xb_hooked = true;
		method = class_getClassMethod(cls,
		    sel_registerName("_outputFormatForSnapshot:"));
		if (method != NULL) {
			method_setImplementation(method, (IMP)snapshot_output_format);
			say("hot: SpringBoard: +[XBApplicationSnapshotManifestImpl _outputFormatForSnapshot:] -> JPEG/PNG\n");
		}
	}
	if (!sb_mc_hooked && darwin_major() >= 25 &&
	    (cls = objc_getClass("MCProfileConnection")) != NULL) {
		sb_mc_hooked = true;
		method = class_getInstanceMethod(cls,
		    sel_registerName("shouldShowSetupAssistant"));
		if (method != NULL) {
			method_setImplementation(method, (IMP)sb26_return_no);
		}
		method = class_getInstanceMethod(cls,
		    sel_registerName("shouldShowCloudConfigurationUI"));
		if (method != NULL) {
			method_setImplementation(method, (IMP)sb26_return_no);
		}
		say("hot: SpringBoard: -[MCProfileConnection shouldShowSetupAssistant/CloudConfigurationUI] -> NO\n");
	}
	if (!sb_rc_hooked &&
	    (cls = objc_getClass("SBRingerControl")) != NULL) {
		sb_rc_hooked = true;
		method = class_getInstanceMethod(cls,
		    sel_registerName("isRingerMuted"));
		if (method != NULL && method_getNumberOfArguments(method) == 2) {
			const char *enc = method_getTypeEncoding(method);
			if (enc != NULL && (enc[0] == 'B' || enc[0] == 'c')) {
				method_setImplementation(method, (IMP)sb26_return_no);
				say("hot: SpringBoard: -[SBRingerControl isRingerMuted] -> NO\n");
			}
		}
	}
}

static int sb_ringer_token = -1;

static void *
sb_ringer_unmute_thread(__unused void *arg)
{
	int tok = -1;

	sleep(2);
	if (notify_register_check("com.apple.springboard.ringerstate", &tok) == 0) {
		sb_ringer_token = tok;
		(void)notify_set_state(tok, 1);
	}
	(void)notify_post("com.apple.springboard.ringerstate");
	say("hot: SpringBoard: com.apple.springboard.ringerstate -> 1 (+2s)\n");

	sleep(8);
	if (sb_ringer_token >= 0) {
		(void)notify_set_state(sb_ringer_token, 1);
	}
	(void)notify_post("com.apple.springboard.ringerstate");
	say("hot: SpringBoard: com.apple.springboard.ringerstate -> 1 (+10s)\n");
	return NULL;
}

static void
sb_start_ringer_unmute(void)
{
	pthread_t thr;

	if (pthread_create(&thr, NULL, sb_ringer_unmute_thread, NULL) == 0) {
		(void)pthread_detach(thr);
	}
}

/* ---- backboardd (iOS 26+): CBBacklightNode + BKButtonHIDEventProcessor ringer state ---- */

static IMP orig_get_backlight_calib;
static IMP orig_bb_button_init;
static IMP orig_bb_migrator_migrate;
static bool bb_cb_hooked;
static bool bb_ringer_hooked;
static bool bb_migrator_hooked;

static bool
bb26_migration_plist_success(void)
{
	static const char path[] =
	    "/private/var/mobile/Library/Preferences/com.apple.migration.plist";
	int fd = open(path, O_RDONLY);
	if (fd < 0) {
		return false;
	}
	struct stat st;
	if (fstat(fd, &st) != 0 || st.st_size <= 0 || st.st_size > 65536) {
		close(fd);
		return false;
	}
	UInt8 *buf = malloc((size_t)st.st_size);
	if (buf == NULL) {
		close(fd);
		return false;
	}
	ssize_t got = 0;
	while (got < st.st_size) {
		ssize_t r = read(fd, buf + got, (size_t)(st.st_size - got));
		if (r <= 0) {
			break;
		}
		got += r;
	}
	close(fd);
	if (got != st.st_size) {
		free(buf);
		return false;
	}
	CFDataRef data = CFDataCreate(kCFAllocatorDefault, buf, (CFIndex)got);
	free(buf);
	if (data == NULL) {
		return false;
	}
	CFPropertyListRef pl = CFPropertyListCreateWithData(kCFAllocatorDefault,
	    data, kCFPropertyListImmutable, NULL, NULL);
	CFRelease(data);
	bool ok = false;
	if (pl != NULL && CFGetTypeID(pl) == CFDictionaryGetTypeID()) {
		CFDictionaryRef dict = (CFDictionaryRef)pl;
		CFTypeRef res = CFDictionaryGetValue(dict, CFSTR("DMLastMigrationResults"));
		if (res != NULL && CFGetTypeID(res) == CFDictionaryGetTypeID()) {
			CFTypeRef succ = CFDictionaryGetValue((CFDictionaryRef)res,
			    CFSTR("success"));
			if (succ != NULL && CFGetTypeID(succ) == CFBooleanGetTypeID() &&
			    CFBooleanGetValue((CFBooleanRef)succ)) {
				ok = true;
			}
		}
		CFTypeRef lsv = CFDictionaryGetValue(dict, CFSTR("LastSystemVersion"));
		if (ok) {
			char ver[32];
			if (lsv == NULL || CFGetTypeID(lsv) != CFStringGetTypeID() ||
			    !CFStringGetCString((CFStringRef)lsv, ver, sizeof(ver),
			    kCFStringEncodingUTF8) || strcmp(ver, "24C101") != 0) {
				ok = false;
			}
		}
	}
	if (pl != NULL) {
		CFRelease(pl);
	}
	return ok;
}

static void
bb26_migrator_worker(__unused void *arg)
{
	Class cls = objc_getClass("BKMigrator");
	id obj;
	SEL alloc_sel = sel_registerName("alloc");
	SEL init_sel = sel_registerName("init");
	SEL migrate_sel = sel_registerName("migrateIfNecessary");
	SEL release_sel = sel_registerName("release");

	if (cls == NULL || orig_bb_migrator_migrate == NULL) {
		say("hot: BKMigrator worker: missing class or original IMP\n");
		return;
	}
	/* stage522: runmigrator publishes the success plist before var_store load
	 * (and restores the same one from the archive).  Once DMLastMigrationResults
	 * says success=YES for this build there is nothing to migrate, so do not
	 * call DMPerformMigrationIfNeeded at all: it would still launch
	 * datamigrator/migrationpluginwrapper and put up the 427s progress screen. */
	if (bb26_migration_plist_success()) {
		say("hot: BKMigrator worker: migration.plist success=1 (24C101) -> skipping original migrateIfNecessary\n");
		return;
	}
	/* stage521: runmigrator restores /private/var (including
	 * com.apple.migration.plist with LastSystemVersion=24C101) from
	 * var_store early in boot.  Let BKMigrator look only after that restore
	 * finishes, otherwise it sees an empty ramfs and starts a full 427s
	 * DataMigration (Apple logo + progress bar) on every boot. */
	{
		static const char gate[] = "/private/var/local/varstore-restored";
		int waited_ms = 0;
		while (access(gate, F_OK) != 0 && waited_ms < 60000) {
			usleep(100000);
			waited_ms += 100;
		}
		if (waited_ms > 0) {
			say("hot: BKMigrator worker: varstore gate waited %d ms (ready=%d)\n",
			    waited_ms, access(gate, F_OK) == 0 ? 1 : 0);
		}
	}
	obj = ((id (*)(id, SEL))objc_msgSend)((id)cls, alloc_sel);
	if (obj != NULL) {
		obj = ((id (*)(id, SEL))objc_msgSend)(obj, init_sel);
	}
	if (obj != NULL) {
		say("hot: BKMigrator worker: migrateIfNecessary running off dataMigrationQueue\n");
		((void (*)(id, SEL))orig_bb_migrator_migrate)(obj, migrate_sel);
		say("hot: BKMigrator worker: migrateIfNecessary returned\n");
		((void (*)(id, SEL))objc_msgSend)(obj, release_sel);
	}
}

static void
bb26_migrate_if_necessary(__unused id self, __unused SEL selector)
{
	/* The stock call blocks dataMigrationQueue in DMPerformMigrationIfNeeded()
	 * on a synchronous datamigrator XPC reply that never arrives while the
	 * launchd job is not spawned.  DataMigrationQueue also services SpringBoard's
	 * data-migration check-in, so the whole UI boot stalls forever.  Offload the
	 * actual migration work to a worker queue and return immediately so the
	 * queue can process check-in, bootstrap system shells, and reach SpringBoard. */
	say("hot: BKMigrator migrateIfNecessary -> async worker (unblock dataMigrationQueue)\n");
	dispatch_async_f(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0),
	    NULL, bb26_migrator_worker);
}

static BOOL
bb26_get_backlight_calib(id self, SEL selector, float *out)
{
	if (orig_get_backlight_calib != NULL &&
	    ((BOOL (*)(id, SEL, float *))orig_get_backlight_calib)(self, selector, out)) {
		return YES;
	}
	if (out == NULL) {
		return NO;
	}
	/* Matches AppleARMBacklight (625 nits max, 155 nits mid, 2 nits min, 100 mA max) */
	out[0] = 100.0f;	/* I_max */
	out[1] = 25.0f;		/* I_mid */
	out[2] = 100.0f;	/* Ihw_max */
	out[3] = 625.0f;	/* Lmax_product */
	out[4] = 155.0f;	/* Lmid_product */
	out[5] = 2.0f;		/* Lmin_product */
	out[6] = 625.0f;	/* Lmax_panel */
	out[7] = 155.0f;	/* Lmid_panel */
	out[8] = 2.0f;		/* Lmin_panel */
	out[9] = 625.0f;	/* milliAmps2NitsScaleFactor */
	return YES;
}

static uint64_t
bb26_ringer_state(__unused id self, __unused SEL selector)
{
	return 1ULL;
}

static id
bb26_button_init_with_context(id self, SEL selector, id ctx)
{
	id res = orig_bb_button_init != NULL ?
	    ((id (*)(id, SEL, id))orig_bb_button_init)(self, selector, ctx) : self;
	if (res != NULL) {
		SEL set_sel = sel_registerName("setRingerState:");
		if (class_getInstanceMethod(object_getClass(res), set_sel) != NULL) {
			((void (*)(id, SEL, uint64_t))objc_msgSend)(res, set_sel, 1ULL);
		}
	}
	return res;
}

static void
bb_image_added(__unused const struct mach_header *header, __unused intptr_t slide)
{
	Class cls;
	Method method;

	hot_try_hook_backdrop_layer("backboardd");

	if (!bb_ringer_hooked &&
	    (cls = objc_getClass("BKButtonHIDEventProcessor")) != NULL) {
		bb_ringer_hooked = true;
		method = class_getInstanceMethod(cls, sel_registerName("ringerState"));
		if (method != NULL) {
			(void)method_setImplementation(method, (IMP)bb26_ringer_state);
		}
		method = class_getInstanceMethod(cls, sel_registerName("initWithContext:"));
		if (method != NULL) {
			orig_bb_button_init = method_setImplementation(method,
			    (IMP)bb26_button_init_with_context);
		}
		say("hot: backboardd: -[BKButtonHIDEventProcessor ringerState] -> 1 (unmuted)\n");
	}
	if (!bb_cb_hooked && (cls = objc_getClass("CBBacklightNode")) != NULL) {
		bb_cb_hooked = true;
		method = class_getInstanceMethod(cls, sel_registerName("getBacklightCalibration:"));
		if (method != NULL) {
			orig_get_backlight_calib = method_setImplementation(method,
			    (IMP)bb26_get_backlight_calib);
			say("hot: backboardd: -[CBBacklightNode getBacklightCalibration:] -> 625-nit fallback\n");
		}
	}
	if (!bb_migrator_hooked && (cls = objc_getClass("BKMigrator")) != NULL) {
		bb_migrator_hooked = true;
		method = class_getInstanceMethod(cls, sel_registerName("migrateIfNecessary"));
		if (method != NULL) {
			orig_bb_migrator_migrate = method_setImplementation(method,
			    (IMP)bb26_migrate_if_necessary);
			say("hot: backboardd: -[BKMigrator migrateIfNecessary] -> async offload\n");
		}
	}
}

/* ---- akd & cdpd (iOS 26+): HotAuth non-SEP Apple ID & iCloud compatibility ---- */

extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *pool);

static void auth_logf(const char *format, ...) __attribute__((format(printf, 1, 2)));
static void
auth_logf(const char *format, ...)
{
	struct stat st;
	char msg[512];
	char line[640];
	va_list ap;
	int fd, n;

	va_start(ap, format);
	(void)vsnprintf(msg, sizeof(msg), format, ap);
	va_end(ap);

	n = snprintf(line, sizeof(line), "%s[%d]: %s\n",
	    getprogname() != NULL ? getprogname() : "?", (int)getpid(), msg);
	if (n <= 0) {
		return;
	}
	if (n > (int)sizeof(line) - 1) {
		n = (int)sizeof(line) - 1;
	}
	fd = open("/private/var/local/hotauth.log",
	    O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
	if (fd >= 0) {
		if (fstat(fd, &st) == 0 && st.st_size > 65536) {
			(void)ftruncate(fd, 0);
		}
		(void)write(fd, line, (size_t)n);
		(void)close(fd);
	}
}

static BOOL
ak_return_no(__unused id self, __unused SEL selector)
{
	return NO;
}

static void
hook_bool_method_no(Class cls, const char *cls_name, const char *sel_name)
{
	SEL sel;
	Method m;
	const char *enc;

	if (cls == NULL) {
		return;
	}
	sel = sel_registerName(sel_name);
	m = class_getInstanceMethod(cls, sel);
	if (m != NULL && method_getNumberOfArguments(m) == 2) {
		enc = method_getTypeEncoding(m);
		if (enc != NULL && (enc[0] == 'B' || enc[0] == 'c')) {
			(void)method_setImplementation(m, (IMP)ak_return_no);
			auth_logf("hooked -[%s %s] -> NO", cls_name, sel_name);
		}
	}
	m = class_getClassMethod(cls, sel);
	if (m != NULL && method_getNumberOfArguments(m) == 2) {
		enc = method_getTypeEncoding(m);
		if (enc != NULL && (enc[0] == 'B' || enc[0] == 'c')) {
			(void)method_setImplementation(m, (IMP)ak_return_no);
			auth_logf("hooked +[%s %s] -> NO", cls_name, sel_name);
		}
	}
}

static bool
json_extract_string(const char *json, const char *key, char *out, size_t cap)
{
	char pat[64];
	const char *p;
	size_t o = 0;

	if (json == NULL || out == NULL || cap == 0) {
		return false;
	}
	out[0] = '\0';
	(void)snprintf(pat, sizeof(pat), "\"%s\"", key);
	p = strstr(json, pat);
	if (p == NULL) {
		return false;
	}
	p += strlen(pat);
	while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n' || *p == ':') {
		p++;
	}
	if (*p != '"') {
		return false;
	}
	p++;
	while (*p != '\0' && *p != '"' && o + 1 < cap) {
		if (*p == '\\' && p[1] != '\0') {
			p++;
		}
		out[o++] = *p++;
	}
	out[o] = '\0';
	return o > 0;
}

static bool
json_extract_u64(const char *json, const char *key, uint64_t *out_val)
{
	char pat[64];
	const char *p;
	char *endp = NULL;

	if (json == NULL || out_val == NULL) {
		return false;
	}
	(void)snprintf(pat, sizeof(pat), "\"%s\"", key);
	p = strstr(json, pat);
	if (p == NULL) {
		return false;
	}
	p += strlen(pat);
	while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n' || *p == ':' || *p == '"') {
		p++;
	}
	if (*p < '0' || *p > '9') {
		return false;
	}
	*out_val = strtoull(p, &endp, 10);
	return endp != p;
}

static bool
hotauthd_query_anisette(const char *op, char *body_out, size_t body_cap)
{
	struct sockaddr_in sin;
	struct timeval tv;
	char req[256];
	char resp[4096];
	const char *hdr_end;
	ssize_t rd;
	size_t total = 0;
	int fd, n;

	if (body_out != NULL && body_cap > 0) {
		body_out[0] = '\0';
	}
	fd = socket(AF_INET, SOCK_STREAM, 0);
	if (fd < 0) {
		return false;
	}
	tv.tv_sec = 10;
	tv.tv_usec = 0;
	(void)setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
	(void)setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

	memset(&sin, 0, sizeof(sin));
	sin.sin_family = AF_INET;
	sin.sin_port = htons(29171);
	sin.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	if (connect(fd, (struct sockaddr *)&sin, sizeof(sin)) != 0) {
		(void)close(fd);
		return false;
	}
	n = snprintf(req, sizeof(req),
	    "GET /v1/anisette?op=%s HTTP/1.1\r\n"
	    "Host: 127.0.0.1:29171\r\n"
	    "Connection: close\r\n\r\n",
	    op != NULL ? op : "fetch");
	if (n > 0) {
		(void)send(fd, req, (size_t)n, 0);
	}
	while (total + 1 < sizeof(resp)) {
		rd = recv(fd, resp + total, sizeof(resp) - 1 - total, 0);
		if (rd <= 0) {
			break;
		}
		total += (size_t)rd;
	}
	(void)close(fd);
	resp[total] = '\0';

	hdr_end = strstr(resp, "\r\n\r\n");
	if (hdr_end == NULL) {
		return false;
	}
	hdr_end += 4;
	if (body_out != NULL && body_cap > 0) {
		(void)strlcpy(body_out, hdr_end, body_cap);
	}
	return true;
}

static id
make_ak_error(int64_t code, const char *desc)
{
	Class err_cls = objc_getClass("NSError");
	CFStringRef cf_dom, cf_desc;
	CFDictionaryRef user_info = NULL;
	const void *keys[1];
	const void *vals[1];
	id err_obj = NULL;

	if (err_cls == NULL) {
		return NULL;
	}
	cf_dom = CFSTR("AKAnisetteError");
	cf_desc = CFStringCreateWithCString(kCFAllocatorDefault,
	    desc != NULL ? desc : "HotAuth Anisette bridge unavailable",
	    kCFStringEncodingUTF8);
	if (cf_desc != NULL) {
		keys[0] = CFSTR("NSLocalizedDescription");
		vals[0] = cf_desc;
		user_info = CFDictionaryCreate(kCFAllocatorDefault, keys, vals, 1,
		    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	}
	err_obj = ((id (*)(id, SEL, id, int64_t, id))objc_msgSend)(
	    (id)err_cls,
	    sel_registerName("errorWithDomain:code:userInfo:"),
	    (id)cf_dom, code, (id)user_info);
	if (user_info != NULL) {
		CFRelease(user_info);
	}
	if (cf_desc != NULL) {
		CFRelease(cf_desc);
	}
	return err_obj;
}

static void
ak_fetch_anisette_common(const char *op, void (^completion)(id, id))
{
	if (completion == NULL) {
		return;
	}
	dispatch_async(dispatch_get_global_queue(0, 0), ^{
		void *pool = objc_autoreleasePoolPush();
		char body[2048];
		char mid[256];
		char otp[256];
		char err_msg[384];
		uint64_t rinfo = 17106176ULL;

		if (!hotauthd_query_anisette(op, body, sizeof(body))) {
			auth_logf("akd %s: hotauthd unreachable on 127.0.0.1:29171", op);
			completion(NULL, make_ak_error(-8004,
			    "hotauthd is not reachable on 127.0.0.1:29171"));
			objc_autoreleasePoolPop(pool);
			return;
		}
		if (strstr(body, "\"ok\":true") != NULL &&
		    json_extract_string(body, "machineID", mid, sizeof(mid)) &&
		    json_extract_string(body, "oneTimePassword", otp, sizeof(otp))) {
			Class cls_ad = objc_getClass("AKAnisetteData");
			id ad = NULL;

			(void)json_extract_u64(body, "routingInfo", &rinfo);
			if (cls_ad != NULL) {
				ad = ((id (*)(id, SEL))objc_msgSend)(
				    ((id (*)(id, SEL))objc_msgSend)((id)cls_ad, sel_registerName("alloc")),
				    sel_registerName("init"));
			}
			if (ad != NULL) {
				CFStringRef cf_mid = CFStringCreateWithCString(kCFAllocatorDefault,
				    mid, kCFStringEncodingUTF8);
				CFStringRef cf_otp = CFStringCreateWithCString(kCFAllocatorDefault,
				    otp, kCFStringEncodingUTF8);
				SEL sel_rinfo = sel_registerName("setRoutingInfo:");
				Method m_rinfo = class_getInstanceMethod(cls_ad, sel_rinfo);

				if (cf_mid != NULL) {
					((void (*)(id, SEL, id))objc_msgSend)(ad,
					    sel_registerName("setMachineID:"), (id)cf_mid);
					CFRelease(cf_mid);
				}
				if (cf_otp != NULL) {
					((void (*)(id, SEL, id))objc_msgSend)(ad,
					    sel_registerName("setOneTimePassword:"), (id)cf_otp);
					CFRelease(cf_otp);
				}
				if (m_rinfo != NULL) {
					char arg_t[16];
					memset(arg_t, 0, sizeof(arg_t));
					method_getArgumentType(m_rinfo, 2, arg_t, sizeof(arg_t) - 1);
					if (arg_t[0] == 'Q' || arg_t[0] == 'q' ||
					    arg_t[0] == 'I' || arg_t[0] == 'i') {
						((void (*)(id, SEL, uint64_t))objc_msgSend)(
						    ad, sel_rinfo, rinfo);
					}
				}
				ad = ((id (*)(id, SEL))objc_msgSend)(ad, sel_registerName("autorelease"));
				auth_logf("akd %s: supplied AKAnisetteData (mid_len=%zu otp_len=%zu rinfo=%llu)",
				    op, strlen(mid), strlen(otp), (unsigned long long)rinfo);
				completion(ad, NULL);
				objc_autoreleasePoolPop(pool);
				return;
			}
		}

		if (!json_extract_string(body, "error", err_msg, sizeof(err_msg))) {
			(void)strlcpy(err_msg,
			    "Open HotAuth -> Settings Sign-In to configure Anisette, or use iCloud Sync (App Password).",
			    sizeof(err_msg));
		}
		auth_logf("akd %s failed: %s", op, err_msg);
		completion(NULL, make_ak_error(-8004, err_msg));
		objc_autoreleasePoolPop(pool);
	});
}

static void
ak_bool_anisette_common(const char *op, void (^completion)(BOOL, id))
{
	if (completion == NULL) {
		return;
	}
	dispatch_async(dispatch_get_global_queue(0, 0), ^{
		void *pool = objc_autoreleasePoolPush();
		char body[2048];
		char err_msg[384];

		if (hotauthd_query_anisette(op, body, sizeof(body)) &&
		    strstr(body, "\"ok\":true") != NULL) {
			auth_logf("akd %s: OK", op);
			completion(YES, NULL);
			objc_autoreleasePoolPop(pool);
			return;
		}
		if (!json_extract_string(body, "error", err_msg, sizeof(err_msg))) {
			(void)strlcpy(err_msg, "Anisette provisioning not configured in HotAuth",
			    sizeof(err_msg));
		}
		auth_logf("akd %s: %s", op, err_msg);
		completion(NO, make_ak_error(-8004, err_msg));
		objc_autoreleasePoolPop(pool);
	});
}

static void
ak_fetch_anisette(__unused id self, __unused SEL selector, __unused BOOL prov,
    void (^completion)(id, id))
{
	ak_fetch_anisette_common(prov ? "fetch_prov" : "fetch", completion);
}

static void
ak_legacy_anisette(__unused id self, __unused SEL selector, __unused id dsid,
    void (^completion)(id, id))
{
	ak_fetch_anisette_common("legacy", completion);
}

static void
ak_provision_anisette(__unused id self, __unused SEL selector,
    void (^completion)(BOOL, id))
{
	ak_bool_anisette_common("provision", completion);
}

static void
ak_sync_anisette(__unused id self, __unused SEL selector, __unused id sim_data,
    void (^completion)(BOOL, id))
{
	ak_bool_anisette_common("sync", completion);
}

static void
ak_erase_anisette(__unused id self, __unused SEL selector,
    void (^completion)(BOOL, id))
{
	ak_bool_anisette_common("erase", completion);
}

static bool akd_baa_hooked;
static bool akd_anisette_hooked;

static void
akd_image_added(__unused const struct mach_header *header, __unused intptr_t slide)
{
	static const char *const baa_classes[] = {
		"AKStrongDeviceIdentitySigner",
		"_AKStrongDeviceIdentitySigner",
		"AKDeviceIdentityWrapper",
		"AKDevice",
	};
	Class cls;
	Method m;
	size_t i;

	if (!akd_baa_hooked && objc_getClass("AKStrongDeviceIdentitySigner") != NULL) {
		akd_baa_hooked = true;
		for (i = 0; i < sizeof(baa_classes) / sizeof(baa_classes[0]); i++) {
			cls = objc_getClass(baa_classes[i]);
			hook_bool_method_no(cls, baa_classes[i], "isStrongDeviceIdentitySupported");
			hook_bool_method_no(cls, baa_classes[i], "isPhysicalDeviceBAAEnabled");
		}
	}

	if (!akd_anisette_hooked &&
	    (cls = objc_getClass("AKNativeAnisetteService")) != NULL) {
		akd_anisette_hooked = true;
		m = class_getInstanceMethod(cls,
		    sel_registerName("fetchAnisetteDataAndProvisionIfNecessary:withCompletion:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)ak_fetch_anisette);
		}
		m = class_getInstanceMethod(cls,
		    sel_registerName("legacyAnisetteDataForDSID:withCompletion:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)ak_legacy_anisette);
		}
		m = class_getInstanceMethod(cls,
		    sel_registerName("provisionAnisetteWithCompletion:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)ak_provision_anisette);
		}
		m = class_getInstanceMethod(cls,
		    sel_registerName("syncAnisetteWithSIMData:completion:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)ak_sync_anisette);
		}
		m = class_getInstanceMethod(cls,
		    sel_registerName("eraseAnisetteWithCompletion:"));
		if (m != NULL) {
			(void)method_setImplementation(m, (IMP)ak_erase_anisette);
		}
		auth_logf("hooked AKNativeAnisetteService -> hotauthd (127.0.0.1:29171)");
	}
}

static void
cdp_set_kc_sync_enabled(__unused id self, __unused SEL selector, BOOL enabled,
    void (^completion)(BOOL, id))
{
	auth_logf("cdpd setUserVisibleKeychainSyncEnabled:%d -> local non-SEP success",
	    (int)enabled);
	if (completion != NULL) {
		completion(YES, NULL);
	}
}

static BOOL
cdp_should_perform_repair(__unused id self, __unused SEL selector,
    __unused BOOL force_fetch, id *out_error)
{
	if (out_error != NULL) {
		*out_error = NULL;
	}
	return NO;
}

static bool cdp_kc_hooked;
static bool cdp_sm_hooked;

static void
cdp_image_added(__unused const struct mach_header *header, __unused intptr_t slide)
{
	Class cls;
	Method m;

	if (!cdp_kc_hooked && (cls = objc_getClass("CDPDKeychainSync")) != NULL) {
		cdp_kc_hooked = true;
		hook_bool_method_no(cls, "CDPDKeychainSync", "isUserVisibleKeychainSyncEnabled");
		m = class_getInstanceMethod(cls,
		    sel_registerName("setUserVisibleKeychainSyncEnabled:withCompletion:"));
		if (m != NULL && method_getNumberOfArguments(m) == 4) {
			(void)method_setImplementation(m, (IMP)cdp_set_kc_sync_enabled);
			auth_logf("hooked -[CDPDKeychainSync setUserVisibleKeychainSyncEnabled:withCompletion:]");
		}
		m = class_getClassMethod(cls,
		    sel_registerName("setUserVisibleKeychainSyncEnabled:withCompletion:"));
		if (m != NULL && method_getNumberOfArguments(m) == 4) {
			(void)method_setImplementation(m, (IMP)cdp_set_kc_sync_enabled);
			auth_logf("hooked +[CDPDKeychainSync setUserVisibleKeychainSyncEnabled:withCompletion:]");
		}
	}
	if (!cdp_sm_hooked && (cls = objc_getClass("CDPDStateMachine")) != NULL) {
		cdp_sm_hooked = true;
		m = class_getInstanceMethod(cls,
		    sel_registerName("shouldPerformRepairWithOptionForceFetch:error:"));
		if (m != NULL && method_getNumberOfArguments(m) == 4) {
			const char *enc = method_getTypeEncoding(m);
			if (enc != NULL && (enc[0] == 'B' || enc[0] == 'c')) {
				(void)method_setImplementation(m, (IMP)cdp_should_perform_repair);
				auth_logf("hooked -[CDPDStateMachine shouldPerformRepairWithOptionForceFetch:error:] -> NO");
			}
		}
	}
}

/* ---- In-process LRCPC2 fix: every ldapur* in executable sections -> ldur* ----
 * iOS 27.3.1 system Swift/C++ code uses ARMv8.4 LDAPUR (RCpc acquire) which
 * SM8150 (ARMv8.2) traps into sleh; a single Swift protocol witness lookup
 * (_getWitnessTable) executes several of them per call.  The launchd early
 * dylib tries to patch the on-disk dyld cache but /System is EROFS, so this
 * process-local pass rewrites every ldapur* instruction in loaded executable
 * section(s) to the matching ldur* encoding (XOR 0x21000000 keeps Rn/Rt/imm)
 * for our injected processes (backboardd, SpringBoard, ...).  This removes
 * all Swift/C++ LRCPC2 traps in those processes, not just a fixed hot list.
 */
static bool
lr_is_ldapur(uint32_t w)
{
	uint32_t hi = w & 0xFFC00000u;

	/* ldapur (64/32), ldapursw, ldapurh/sh, ldapurb/sb */
	return hi == 0xD9400000u || hi == 0x99400000u || hi == 0x99800000u ||
	    hi == 0x59400000u || hi == 0x59C00000u ||
	    hi == 0x19400000u || hi == 0x19C00000u;
}

static void
lr_flush_icache(void *p, size_t len)
{
	uintptr_t start = (uintptr_t)p & ~(uintptr_t)15;
	uintptr_t end = ((uintptr_t)p + len + 15) & ~(uintptr_t)15;

	for (uintptr_t a = start; a < end; a += 16) {
		__asm__ volatile("dc cvau, %0" :: "r"(a));
	}
	__asm__ volatile("dsb ish" ::: "memory");
	for (uintptr_t a = start; a < end; a += 16) {
		__asm__ volatile("ic ivau, %0" :: "r"(a));
	}
	__asm__ volatile("dsb ish" ::: "memory");
	__asm__ volatile("isb" ::: "memory");
}

static void
lr_inproc_patch_image(const struct mach_header *mh, intptr_t slide)
{
	const struct mach_header_64 *mh64;
	const struct load_command *lc;
	uint64_t header_vmaddr = 0;
	bool have_text = false;
	long ps = sysconf(_SC_PAGESIZE);
	unsigned patched = 0, failed = 0, sections = 0;
	const char *name = NULL;
	uint32_t icount;

	if (mh == NULL || mh->magic != MH_MAGIC_64) {
		return;
	}
	mh64 = (const struct mach_header_64 *)mh;
	icount = _dyld_image_count();
	for (uint32_t k = 0; k < icount; k++) {
		if (_dyld_get_image_header(k) == mh) {
			name = _dyld_get_image_name(k);
			break;
		}
	}
	if (name == NULL) {
		name = "<unnamed>";
	}
	if (ps <= 0) {
		ps = 16384;
	}
	/* The mach_header sits at the start of the __TEXT segment. */
	lc = (const struct load_command *)((const uint8_t *)mh + sizeof(*mh64));
	for (uint32_t c = 0; c < mh64->ncmds; c++) {
		if (lc->cmd == LC_SEGMENT_64) {
			const struct segment_command_64 *seg = (const void *)lc;
			if (strncmp(seg->segname, "__TEXT", 16) == 0) {
				header_vmaddr = seg->vmaddr;
				have_text = true;
				break;
			}
		}
		if (lc->cmdsize == 0) {
			break;
		}
		lc = (const struct load_command *)((const uint8_t *)lc + lc->cmdsize);
	}
	if (!have_text) {
		return;
	}
	lc = (const struct load_command *)((const uint8_t *)mh + sizeof(*mh64));
	for (uint32_t c = 0; c < mh64->ncmds; c++) {
		if (lc->cmd == LC_SEGMENT_64) {
			const struct segment_command_64 *seg = (const void *)lc;
			const struct section_64 *sects = (const void *)(seg + 1);
			for (uint32_t s = 0; s < seg->nsects; s++) {
				const struct section_64 *sec = &sects[s];
				if ((sec->flags & (S_ATTR_PURE_INSTRUCTIONS |
				    S_ATTR_SOME_INSTRUCTIONS)) == 0 || sec->size < 4) {
					continue;
				}
				if (sec->addr < header_vmaddr) {
					continue;
				}
				uintptr_t base = (uintptr_t)mh + (uintptr_t)(sec->addr - header_vmaddr);
				size_t nins = (size_t)sec->size / 4;
				volatile uint32_t *wp = (volatile uint32_t *)base;
				unsigned hits = 0;
				for (size_t i = 0; i < nins; i++) {
					if (lr_is_ldapur(wp[i])) {
						hits++;
					}
				}
				if (hits == 0) {
					continue;
				}
				sections++;
				vm_address_t pstart = (vm_address_t)base & ~((vm_address_t)ps - 1);
				vm_address_t pend = ((vm_address_t)base + (vm_size_t)sec->size + ps - 1) & ~((vm_address_t)ps - 1);
				kern_return_t kr = vm_protect(mach_task_self(), pstart,
				    pend - pstart, FALSE,
				    VM_PROT_READ | VM_PROT_WRITE | VM_PROT_EXECUTE | VM_PROT_COPY);
				if (kr != KERN_SUCCESS) {
					auth_logf("lrcpc scan %s sect=%.16s+%#llx vm_protect RWX failed kr=%d",
					    name, sec->sectname, (unsigned long long)sec->addr, (int)kr);
					failed += hits;
					continue;
				}
				for (size_t i = 0; i < nins; i++) {
					uint32_t cur = wp[i];
					if (lr_is_ldapur(cur)) {
						wp[i] = cur ^ 0x21000000u;
						patched++;
					}
				}
				lr_flush_icache((void *)base, (size_t)sec->size);
				kr = vm_protect(mach_task_self(), pstart, pend - pstart, FALSE,
				    VM_PROT_READ | VM_PROT_EXECUTE);
				if (kr != KERN_SUCCESS) {
					auth_logf("lrcpc scan %s sect=%.16s+%#llx vm_protect RX restore failed kr=%d",
					    name, sec->sectname, (unsigned long long)sec->addr, (int)kr);
					failed += hits;
				}
			}
		}
		if (lc->cmdsize == 0) {
			break;
		}
		lc = (const struct load_command *)((const uint8_t *)lc + lc->cmdsize);
	}
	if (patched != 0 || failed != 0) {
		auth_logf("lrcpc scan %s: patched=%u failed=%u sections=%u",
		    name, patched, failed, sections);
	}
}

static void
lr_inproc_image_added(const struct mach_header *mh, intptr_t slide)
{
	lr_inproc_patch_image(mh, slide);
}

__attribute__((constructor))
static void
hot_sysfix_init(void)
{
	const char *name = getprogname();

	if (name == NULL) {
		return;
	}
	if (strcmp(name, "containermanagerd") == 0 ||
	    strcmp(name, "containermanagerd_system") == 0) {
		_dyld_register_func_for_add_image(cm_image_added);
		cm_image_added(NULL, 0);
	} else if (strcmp(name, "backboardd") == 0) {
		_dyld_register_func_for_add_image(lr_inproc_image_added);
		/*
		 * Disable 10-bit deep framebuffer (b3a8) and Apple framebuffer
		 * compression BEFORE backboardd's main() opens IOMFB / QuartzCore
		 * (2.6 s before HotMetal2.bundle loads on Boot #1), ensuring a
		 * plain 8-bit BGRA swapchain and full 60 Hz gpu_direct compositing.
		 */
		(void)setenv("CA_DISABLE_FRAMEBUFFER_COMPRESSION", "1", 1);
		/* Avoid CFPreferences/os_log before backboardd registers HID services:
		   logd waits on IOHID while backboardd would wait on logd in firehose
		   (deadlock, backboardd stuck in firehose_send_register). */
		if (darwin_major() >= 25) {
			_dyld_register_func_for_add_image(bb_image_added);
			bb_image_added(NULL, 0);
		}
	} else if (strcmp(name, "SpringBoard") == 0) {
		_dyld_register_func_for_add_image(lr_inproc_image_added);
		_dyld_register_func_for_add_image(sb_image_added);
		sb_image_added(NULL, 0);
		sb_start_ringer_unmute();
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1 * NSEC_PER_SEC),
		    dispatch_get_main_queue(), ^{ sbbl_init(); });
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 4 * NSEC_PER_SEC),
		    dispatch_get_main_queue(), ^{ sbbl_init(); });
	} else if (strcmp(name, "akd") == 0) {
		_dyld_register_func_for_add_image(akd_image_added);
		akd_image_added(NULL, 0);
	} else if (strcmp(name, "cdpd") == 0) {
		_dyld_register_func_for_add_image(cdp_image_added);
		cdp_image_added(NULL, 0);
	}
}
