// SPDX-FileCopyrightText: 2026 MindOne Contributors
// SPDX-License-Identifier: MIT

#import <Foundation/Foundation.h>
#import <dlfcn.h>
#import <objc/message.h>
#import <sys/stat.h>
#import <unistd.h>

static int extract_tar(const char *tarPath, const char *destDir) {
    FILE *fp = fopen(tarPath, "rb");
    if (!fp) {
        perror(tarPath);
        return 1;
    }
    unsigned char hdr[512];
    char longName[4096] = {0};
    while (fread(hdr, 1, 512, fp) == 512) {
        int zero = 1;
        for (int i = 0; i < 512; i++) {
            if (hdr[i]) {
                zero = 0;
                break;
            }
        }
        if (zero) {
            break;
        }
        char name[512] = {0};
        if (longName[0]) {
            strlcpy(name, longName, sizeof(name));
            longName[0] = 0;
        } else {
            char prefix[156] = {0};
            char base[101] = {0};
            memcpy(base, hdr, 100);
            memcpy(prefix, hdr + 345, 155);
            if (prefix[0]) {
                snprintf(name, sizeof(name), "%s/%s", prefix, base);
            } else {
                strlcpy(name, base, sizeof(name));
            }
        }
        unsigned long long size = strtoull((const char *)(hdr + 124), NULL, 8);
        unsigned int mode = (unsigned int)strtoul((const char *)(hdr + 100), NULL, 8);
        char type = (char)hdr[156];
        if (type == 'L') {
            size_t rlen = size < sizeof(longName) - 1 ? (size_t)size : sizeof(longName) - 1;
            fread(longName, 1, rlen, fp);
            longName[rlen] = 0;
            size_t pad = ((size + 511) & ~511ULL) - rlen;
            if (pad) {
                fseeko(fp, (off_t)pad, SEEK_CUR);
            }
            continue;
        }
        if (strstr(name, "..") || name[0] == '/') {
            fseeko(fp, (off_t)((size + 511) & ~511ULL), SEEK_CUR);
            continue;
        }
        NSString *full = [@(destDir) stringByAppendingPathComponent:@(name)];
        NSFileManager *fm = NSFileManager.defaultManager;
        if (type == '5') {
            [fm createDirectoryAtPath:full withIntermediateDirectories:YES attributes:nil error:nil];
            chmod(full.fileSystemRepresentation, mode ? (mode & 0777) : 0755);
            chown(full.fileSystemRepresentation, 0, 0);
        } else if (type == '2') {
            char linkTarget[101] = {0};
            memcpy(linkTarget, hdr + 157, 100);
            [fm createDirectoryAtPath:full.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
            unlink(full.fileSystemRepresentation);
            symlink(linkTarget, full.fileSystemRepresentation);
        } else if (type == '0' || type == 0) {
            [fm createDirectoryAtPath:full.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
            FILE *out = fopen(full.fileSystemRepresentation, "wb");
            unsigned char buf[16384];
            unsigned long long rem = size;
            while (rem > 0) {
                size_t chunk = rem > sizeof(buf) ? sizeof(buf) : (size_t)rem;
                size_t got = fread(buf, 1, chunk, fp);
                if (got == 0) {
                    break;
                }
                if (out) {
                    fwrite(buf, 1, got, out);
                }
                rem -= got;
            }
            if (out) {
                fclose(out);
            }
            chmod(full.fileSystemRepresentation, mode ? (mode & 0777) : 0644);
            chown(full.fileSystemRepresentation, 0, 0);
            size_t pad = (512 - (size % 512)) % 512;
            if (pad) {
                fseeko(fp, (off_t)pad, SEEK_CUR);
            }
        } else {
            fseeko(fp, (off_t)((size + 511) & ~511ULL), SEEK_CUR);
        }
    }
    fclose(fp);
    return 0;
}

static int register_app(NSString *appPath) {
    dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_NOW);
    NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[appPath stringByAppendingPathComponent:@"Info.plist"]];
    NSString *bid = info[@"CFBundleIdentifier"];
    if (!bid.length) {
        fprintf(stderr, "lsreg: missing CFBundleIdentifier in %s\n", appPath.UTF8String);
        return 1;
    }
    Class wsCls = NSClassFromString(@"LSApplicationWorkspace");
    id ws = ((id (*)(id, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace"));
    NSDictionary *dict = @{
        @"ApplicationType": @"System",
        @"CFBundleIdentifier": bid,
        @"CodeInfoIdentifier": bid,
        @"Path": appPath,
        @"IsDemotedApp": @NO,
        @"IsDeletable": @NO,
    };
    SEL regSel = sel_registerName("registerApplicationDictionary:");
    BOOL ok = NO;
    if ([ws respondsToSelector:regSel]) {
        ok = ((BOOL (*)(id, SEL, id))objc_msgSend)(ws, regSel, dict);
        printf("registerApplicationDictionary(%s) -> %d\n", bid.UTF8String, ok ? 1 : 0);
    }
    if (!ok) {
        SEL rebSel = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
        if ([ws respondsToSelector:rebSel]) {
            ok = ((BOOL (*)(id, SEL, BOOL, BOOL, BOOL))objc_msgSend)(ws, rebSel, YES, YES, YES);
            printf("rebuildApplicationDatabases -> %d\n", ok ? 1 : 0);
        }
    }
    return ok ? 0 : 1;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc < 2) {
            fprintf(stderr, "usage: lsreg register /Applications/X.app | lsreg untar FILE DEST | lsreg rebuild\n");
            return 2;
        }
        if (!strcmp(argv[1], "untar") && argc >= 4) {
            return extract_tar(argv[2], argv[3]);
        }
        if (!strcmp(argv[1], "register") && argc >= 3) {
            return register_app(@(argv[2]));
        }
        if (!strcmp(argv[1], "rebuild")) {
            dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_NOW);
            Class wsCls = NSClassFromString(@"LSApplicationWorkspace");
            id ws = ((id (*)(id, SEL))objc_msgSend)(wsCls, sel_registerName("defaultWorkspace"));
            SEL rebSel = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
            BOOL ok = [ws respondsToSelector:rebSel] &&
                      ((BOOL (*)(id, SEL, BOOL, BOOL, BOOL))objc_msgSend)(ws, rebSel, YES, YES, YES);
            printf("rebuild -> %d\n", ok ? 1 : 0);
            return ok ? 0 : 1;
        }
        return 2;
    }
}
