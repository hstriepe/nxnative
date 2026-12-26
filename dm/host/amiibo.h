// Amiibo from their ID alone (hle_amiibo.c; the picker, amiibo_pick.h): the host's NFC reader (hle_sdk16.c, nn::nfp) reads a raw NTAG215 image, and everything it reads of one in
// the clear is in the amiibo's ID: the 7-byte UID (made up, kept per game), the model block and the write counter. So a picked amiibo becomes a small image made for the
// game, written once into its amiibo folder and scanned like any dump; what the game writes goes where the reader keeps it, under that UID. Pure: tests/t_amiibo_pick.c checks it.
//
// The amiibo ID, as AmiiboAPI writes it ("0x01000000037c0002"), is the tag's model block in the tag's own byte order (NTAG215 page 21-22, bytes 0x54-0x5B): character ID (2 bytes),
// variant (1), figure type (1: 0 figure, 1 card, 2 yarn, 3 band, 4 block), model number (2, big-endian), amiibo series (1), 0x02.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define AMIIBO_DUMP_SIZE 540   // an NTAG215's 135 pages

// "0x01000000037c0002", "01000000037c0002" or "01000000-037c0002" → the ID; 0 when it is not 16 hex digits
static inline uint64_t amiibo_parse_id(const char *s) {
    if (!s) return 0;
    while (*s == ' ' || *s == '\t') s++;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    uint64_t v = 0; int n = 0;
    for (; *s && n < 16; s++) {
        int c = *s, d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : c == '-' ? -2 : -1;
        if (d == -2) continue;
        if (d < 0) break;
        v = v << 4 | (uint64_t)d; n++;
    }
    return n == 16 ? v : 0;
}
static inline void amiibo_id_str(uint64_t id, char out[19]) { snprintf(out, 19, "0x%016llx", (unsigned long long)id); }
static inline uint8_t amiibo_id_byte(uint64_t id, int i) { return (uint8_t)(id >> (56 - 8 * i)); }   // byte i of the ID as written
static inline int amiibo_type(uint64_t id) { return amiibo_id_byte(id, 3); }                         // 0 figure, 1 card, 2 yarn, 3 band, 4 block
static inline int amiibo_game_series(uint64_t id) { return (int)(id >> 54); }                         // the first 10 bits (AmiiboAPI's game_series key, 0x… of 3 hex digits ≫ 2)

// The raw image of a new tag of this ID (AMIIBO_DUMP_SIZE bytes): UID from entropy (the first byte NXP's 0x04) with its two check bytes, the lock and capability bytes
// (F1 10 FF EE, which the reader checks), write counter 0, the model block from the ID. The encrypted pages stay zero: the reader keeps a game's data itself
static inline void amiibo_dump_make(uint8_t out[AMIIBO_DUMP_SIZE], uint64_t id, uint64_t entropy) {
    memset(out, 0, AMIIBO_DUMP_SIZE);
    uint8_t u[7] = {0x04};
    for (int i = 1; i < 7; i++) u[i] = (uint8_t)(entropy >> (8 * i));
    out[0] = u[0]; out[1] = u[1]; out[2] = u[2]; out[3] = (uint8_t)(0x88 ^ u[0] ^ u[1] ^ u[2]);
    memcpy(out + 4, u + 3, 4); out[8] = (uint8_t)(u[3] ^ u[4] ^ u[5] ^ u[6]);
    out[9] = 0x48; out[0x0A] = 0x0F; out[0x0B] = 0xE0;          // internal byte, static lock bytes as on a figure
    out[0x0C] = 0xF1; out[0x0D] = 0x10; out[0x0E] = 0xFF; out[0x0F] = 0xEE;   // capability container
    out[0x10] = 0xA5;                                           // the amiibo data's magic; the write counter (0x11-0x12, big-endian) starts at 0
    for (int i = 0; i < 8; i++) out[0x54 + i] = amiibo_id_byte(id, i);
}
// The ID in an image's model block
static inline uint64_t amiibo_dump_id(const uint8_t *dump) { uint64_t v = 0; for (int i = 0; i < 8; i++) v = v << 8 | dump[0x54 + i]; return v; }

// The packed table (dm/amiibo.tsv, pack_app.py): "<id>\t<name>\t<game series>\t<type>\t<this game: 1 or 0>" per amiibo, '#' lines are comments.
// The name of an ID into out (empty when the table has no row of it); returns 1 when found
static inline int amiibo_table_name(FILE *f, uint64_t id, char *out, size_t cap) {
    char line[512]; if (cap) out[0] = 0;
    rewind(f);
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || amiibo_parse_id(line) != id) continue;
        char *a = strchr(line, '\t'); if (!a) return 0;
        char *b = strchr(++a, '\t'); if (b) *b = 0; else { size_t n = strlen(a); while (n && (a[n - 1] == '\n' || a[n - 1] == '\r')) a[--n] = 0; }
        snprintf(out, cap, "%s", a);
        return 1;
    }
    return 0;
}
