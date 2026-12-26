// Amiibo picked by their ID (amiibo.h): the picker (front_mac.m, amiibo_pick.h) and DM_CTL "amiibo-id <id>" lay an amiibo on the host's NFC reader
// (hle_sdk16.c) without a dump of the player's own. Each game keeps its own image of each amiibo it was given, "<name> [<id>].bin" in its amiibo folder (DM_AMIIBO_DIR, else an
// "amiibo" folder beside its save folder, else under DM_ROOT): made once with a random UID and scanned like any dump from then on, so the game sees the same figure again,
// and the reader keeps what the game writes under that UID, apart from every other game's. The names come from the app's dm/amiibo.tsv (pack_app.py), which the picker lists.
#include "hle.h"
#include "amiibo.h"
#include <dirent.h>
#include <errno.h>
#include <sys/stat.h>

uint64_t dm_entropy64(void);              // hle_os.c
int dm_amiibo_scan(const char *path);     // hle_sdk16.c: 1 on the reader, 0 not a dump, -1 another amiibo is active

static char g_table[1100];   // dm/amiibo.tsv beside the modules (dm_amiibo_init), empty when the app has none
void dm_amiibo_init(const char *module_dir) {   // main.c: the app's dm folder
    const char *e = getenv("DM_AMIIBO_TABLE"); struct stat st;
    if (e && *e) snprintf(g_table, sizeof g_table, "%s", e);
    else if (module_dir) snprintf(g_table, sizeof g_table, "%s/amiibo.tsv", module_dir);
    if (g_table[0] && stat(g_table, &st)) g_table[0] = 0;
}
const char *dm_amiibo_table(void) { return g_table[0] ? g_table : NULL; }

static int amiibo_dir(char *p, size_t n) {
    const char *e = getenv("DM_AMIIBO_DIR");
    if (e && *e) return snprintf(p, n, "%s", e) < (int)n;
    if ((e = getenv("DM_SAVE")) && *e) {
        snprintf(p, n, "%s", e); size_t k = strlen(p); while (k > 1 && p[k - 1] == '/') p[--k] = 0;
        char *sl = strrchr(p, '/'); if (sl) *sl = 0;
        return strlcat(p, "/amiibo", n) < n;
    }
    return snprintf(p, n, "%s/amiibo", getenv("DM_ROOT") ?: ".") < (int)n;
}
static void mkdirs(const char *dir) {
    char p[1024]; snprintf(p, sizeof p, "%s", dir);
    for (char *s = p + 1; *s; s++) if (*s == '/') { *s = 0; mkdir(p, 0755); *s = '/'; }
    mkdir(p, 0755);
}

// The game's image of this amiibo: found by its "[<id>].bin" ending, else made. 1 with its path in out
static int amiibo_image(uint64_t id, char *out, size_t cap) {
    char dir[1024], tail[32]; if (!amiibo_dir(dir, sizeof dir)) return 0;
    snprintf(tail, sizeof tail, "[%016llx].bin", (unsigned long long)id);
    DIR *d = opendir(dir); struct dirent *de; int found = 0;
    while (d && (de = readdir(d))) {
        size_t n = strlen(de->d_name), t = strlen(tail);
        if (n >= t && !strcmp(de->d_name + n - t, tail)) { snprintf(out, cap, "%s/%s", dir, de->d_name); found = 1; break; }
    }
    if (d) closedir(d);
    if (found) return 1;
    char name[128] = "", safe[128];
    FILE *tf = g_table[0] ? fopen(g_table, "r") : NULL;
    if (tf) { amiibo_table_name(tf, id, name, sizeof name); fclose(tf); }
    size_t k = 0; for (const char *s = name[0] ? name : "amiibo"; *s && k + 1 < sizeof safe; s++) safe[k++] = *s == '/' || *s == ':' ? '-' : *s;   // a file name
    safe[k] = 0;
    mkdirs(dir);
    if (snprintf(out, cap, "%s/%s %s", dir, safe, tail) >= (int)cap) return 0;
    uint8_t dump[AMIIBO_DUMP_SIZE]; amiibo_dump_make(dump, id, dm_entropy64());
    char tmp[1200]; snprintf(tmp, sizeof tmp, "%s.new", out);
    FILE *f = fopen(tmp, "wb");
    int ok = f && fwrite(dump, 1, sizeof dump, f) == sizeof dump;
    if (f && fclose(f)) ok = 0;
    if (!ok || rename(tmp, out)) { unlink(tmp); LOG("[RED] amiibo: cannot write %s: %s", out, strerror(errno)); return 0; }
    LOG("amiibo: made %s for this game (UID %02x%02x%02x%02x%02x%02x%02x)", out, dump[0], dump[1], dump[2], dump[4], dump[5], dump[6], dump[7]);
    return 1;
}
const char *dm_system_dir(char *buf, size_t n) __attribute__((warn_unused_result));   // hle_fs.c (hle.h): use what it returns; buf is only its scratch
static int env_int(const char *k, int dflt) { const char *e = getenv(k); return e && *e ? atoi(e) : dflt; }

// The application-area file hle_sdk16.c keeps for an image's UID: <DM_SYSTEM_DIR>/host/amiibo/<UID>.area (the access ID, then 0xD8 bytes)
#define AREA_SIZE 0xD8
static int area_path(const uint8_t *dump, char *out, size_t n) {
    char t[1024]; const char *sys = dm_system_dir(t, sizeof t);
    if (!*sys) return 0;
    return snprintf(out, n, "%s/host/amiibo/%02X%02X%02X%02X%02X%02X%02X.area", sys, dump[0], dump[1], dump[2], dump[4], dump[5], dump[6], dump[7]) < (int)n;
}
static int read_image(const char *path, uint8_t *dump, size_t cap, size_t *len) {
    FILE *f = fopen(path, "rb"); if (!f) return 0;
    *len = fread(dump, 1, cap, f); fclose(f);
    return *len >= AMIIBO_DUMP_SIZE;
}
static int write_file(const char *path, const void *data, size_t len) {
    char tmp[1400]; snprintf(tmp, sizeof tmp, "%s.new", path);
    FILE *f = fopen(tmp, "wb");
    int ok = f && fwrite(data, 1, len, f) == len;
    if (f && fclose(f)) ok = 0;
    if (!ok || rename(tmp, path)) { unlink(tmp); LOG("[RED] amiibo: cannot write %s: %s", path, strerror(errno)); return 0; }
    return 1;
}

// DM_AMIIBO_FRESH_UID (profile amiibo_fresh_uid): the image gets a new UID before each scan, and its application area moves with it, so a game that allows each figure once a
// day by its UID (Breath of the Wild: AmiiboTouchHistory, WolfLink_TodayFirstDetectedUID) sees one it has not met today, with the data it wrote on the figure before
static void fresh_uid(const char *path) {
    uint8_t dump[4096], u[AMIIBO_DUMP_SIZE]; size_t len;
    if (!read_image(path, dump, sizeof dump, &len)) return;
    char from[1200], to[1200];
    if (!area_path(dump, from, sizeof from)) return;
    amiibo_dump_make(u, amiibo_dump_id(dump), dm_entropy64());
    memcpy(dump, u, 9);   // the UID and its two check bytes; the rest of the image as it was
    if (!area_path(dump, to, sizeof to) || !write_file(path, dump, len)) return;
    char dir[1200]; snprintf(dir, sizeof dir, "%s", to); char *sl = strrchr(dir, '/'); if (sl) { *sl = 0; mkdirs(dir); }
    if (rename(from, to) && errno != ENOENT) LOG("[RED] amiibo: cannot move %s to the new UID: %s", from, strerror(errno));
    LOG("amiibo: new UID %02x%02x%02x%02x%02x%02x%02x for this scan (DM_AMIIBO_FRESH_UID)", dump[0], dump[1], dump[2], dump[4], dump[5], dump[6], dump[7]);
}

// DM_AMIIBO_WOLF_HEARTS (profile amiibo_wolf_hearts, 3 to 20; 0 none): Breath of the Wild takes Wolf Link's hearts from Twilight Princess HD's data on the Wolf Link amiibo
// (application area 0x1019c800, byte 0x12 in quarter hearts, read at main+0xacd564 and clamped to 80, then rounded up to whole hearts between 3 and 20 at main+0xb40838).
// A picked amiibo has none, so he came with 3. The area is written with them (made when missing; the rest of an area TPHD wrote is kept)
#define WOLF_LINK_ID 0x01030000024f0902ull
#define TPHD_AREA_ID 0x1019c800u
static void wolf_hearts(const char *path, int hearts) {
    uint8_t dump[4096], raw[4 + AREA_SIZE] = {0}; size_t len; char ap[1200];
    if (!read_image(path, dump, sizeof dump, &len) || !area_path(dump, ap, sizeof ap)) return;
    FILE *f = fopen(ap, "rb"); uint32_t id = 0;
    if (f) { if (fread(raw, 1, sizeof raw, f) != sizeof raw) memset(raw, 0, sizeof raw); fclose(f); }
    memcpy(&id, raw, 4);
    if (id != TPHD_AREA_ID) { memset(raw, 0, sizeof raw); id = TPHD_AREA_ID; memcpy(raw, &id, 4); }
    if (raw[4 + 0x12] == (uint8_t)(hearts * 4)) return;
    raw[4 + 0x12] = (uint8_t)(hearts * 4);
    char dir[1200]; snprintf(dir, sizeof dir, "%s", ap); char *sl = strrchr(dir, '/'); if (sl) { *sl = 0; mkdirs(dir); }
    if (write_file(ap, raw, sizeof raw)) LOG("amiibo: Wolf Link's Twilight Princess HD data: %d hearts (DM_AMIIBO_WOLF_HEARTS)", hearts);
}

// Lay the amiibo of this ID on the reader (any thread): 1 on it, 0 not made, -1 another amiibo is still active (hle_sdk16.c)
int dm_amiibo_scan_id(uint64_t id) {
    char p[1300];
    if (!id || !amiibo_image(id, p, sizeof p)) return 0;
    if (env_int("DM_AMIIBO_FRESH_UID", DM_GAME_AMIIBO_FRESH_UID)) fresh_uid(p);
    int hearts = env_int("DM_AMIIBO_WOLF_HEARTS", DM_GAME_AMIIBO_WOLF_HEARTS);
    if (id == WOLF_LINK_ID && hearts >= 3 && hearts <= 20) wolf_hearts(p, hearts);
    return dm_amiibo_scan(p);
}
