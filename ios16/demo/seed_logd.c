// SPDX-FileCopyrightText: 2026 MindOne Contributors
// SPDX-License-Identifier: MIT

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

static int ensure_dir(const char *p, mode_t m) {
    if (mkdir(p, m) < 0 && errno != EEXIST) {
        perror(p);
        return 1;
    }
    if (chown(p, 272, 272) < 0) {
        perror(p);
        return 1;
    }
    if (chmod(p, m) < 0) {
        perror(p);
        return 1;
    }
    return 0;
}

static int ensure_migrated(const char *dir) {
    char p[256];
    snprintf(p, sizeof(p), "%s/.migrated", dir);
    int fd = open(p, O_CREAT | O_TRUNC | O_WRONLY, 0644);
    if (fd < 0) {
        perror(p);
        return 1;
    }
    close(fd);
    if (chown(p, 272, 272) < 0) {
        perror(p);
        return 1;
    }
    if (chmod(p, 0644) < 0) {
        perror(p);
        return 1;
    }
    return 0;
}

int main(void) {
    int rc = 0;
    rc |= ensure_dir("/Library/Preferences", 0755);
    chown("/Library/Preferences", 0, 0);
    rc |= ensure_dir("/Library/Preferences/Logging", 0755);
    rc |= ensure_dir("/Library/Preferences/Logging/Processes", 0755);
    rc |= ensure_dir("/Library/Preferences/Logging/Subsystems", 0755);
    rc |= ensure_migrated("/Library/Preferences/Logging");
    rc |= ensure_dir("/private/var/db/diagnostics", 0751);
    rc |= ensure_dir("/private/var/db/uuidtext", 0755);
    rc |= ensure_dir("/private/var/db/diagnostics/timesync", 0755);
    rc |= ensure_migrated("/private/var/db/diagnostics");
    rc |= ensure_migrated("/private/var/db/uuidtext");
    rc |= ensure_migrated("/private/var/db/diagnostics/timesync");
    struct stat st;
    if (stat("/Library/Preferences/Logging/.migrated", &st) == 0) {
        printf("seed_logd: ok uid=%u gid=%u mode=0%o size=%lld\n",
               st.st_uid, st.st_gid, st.st_mode & 07777, (long long)st.st_size);
    }
    return rc;
}
