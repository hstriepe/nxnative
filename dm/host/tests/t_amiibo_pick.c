// The amiibo picker's logic (amiibo_pick.h): the table, this game's list against all, grouping, the recent list, the query, moving with repeat and pages, and the buttons
// that open, pick, cancel and settle, without a window or a controller
#include "../amiibo_pick.h"

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)
static int items(const amiibo_pick *p) { int n = 0; for (int r = 0; r < p->nrows; r++) n += !p->rows[r].header; return n; }
static const char *sel_name(const amiibo_pick *p) { return p->sel >= 0 && !p->rows[p->sel].header ? p->e[p->rows[p->sel].entry].name : ""; }

int main(void) {
    FILE *f = tmpfile();
    fputs("# id\tname\tseries\ttype\tgame\n"
          "0x01000000034b0902\tLink - Ocarina of Time\tThe Legend of Zelda\t0\t1\n"
          "0x0100000003530902\tLink - Archer\tThe Legend of Zelda\t0\t1\n"
          "0x01030000024f0902\tMidna & Wolf Link\tThe Legend of Zelda\t0\t1\n"
          "0x0140000003550902\tGuardian\tThe Legend of Zelda\t0\t1\n"
          "0x0438000103000502\tSandy\tAnimal Crossing\t1\t0\n"
          "0x0000000000000002\tMario\tSuper Mario\t0\t0\n"
          "bad line\n", f);
    rewind(f);
    amiibo_pick p; memset(&p, 0, sizeof p);
    CHECK(!ap_load(&p, f) && p.n == 6 && p.ngame == 4, "the table: six amiibo, four of this game");
    fclose(f);
    ap_open(&p, 0);
    CHECK(p.phase == AP_OPEN && items(&p) == 4 && p.rows[0].header && !strcmp(p.rows[0].title, "The Legend of Zelda"), "this game's amiibo, under their series");
    CHECK(!strcmp(sel_name(&p), "Link - Ocarina of Time"), "the first amiibo is selected");
    CHECK(ap_step(&p, 0.0, AP_DOWN) == AP_MOVED && !strcmp(sel_name(&p), "Link - Archer"), "down moves");
    CHECK(ap_step(&p, 0.1, AP_DOWN) == AP_NONE, "held: no repeat before the delay");
    CHECK(ap_step(&p, 0.4, AP_DOWN) == AP_MOVED && !strcmp(sel_name(&p), "Midna & Wolf Link"), "held: repeats after the delay");
    CHECK(ap_step(&p, 0.5, AP_DOWN) == AP_MOVED && !strcmp(sel_name(&p), "Guardian"), "and on");
    CHECK(ap_step(&p, 0.6, AP_DOWN) == AP_NONE && !strcmp(sel_name(&p), "Guardian"), "stops at the end");
    ap_step(&p, 0.7, 0);
    CHECK(ap_step(&p, 0.8, AP_L) == AP_MOVED && !strcmp(sel_name(&p), "Link - Ocarina of Time"), "L: a page up, to the start");
    ap_step(&p, 0.9, 0);
    CHECK(ap_step(&p, 1.0, AP_Y) == AP_TOGGLE && items(&p) == 6 && !strcmp(sel_name(&p), "Link - Ocarina of Time"), "Y: every amiibo, the selection kept");
    int headers = 0; for (int r = 0; r < p.nrows; r++) headers += p.rows[r].header;
    CHECK(headers == 3, "every amiibo: three series");
    ap_step(&p, 1.1, 0); ap_step(&p, 1.2, AP_Y); ap_step(&p, 1.3, 0);
    CHECK(items(&p) == 4, "Y again: this game's");
    ap_set_query(&p, "wolf");
    CHECK(items(&p) == 1 && !strcmp(sel_name(&p), "Midna & Wolf Link"), "the query filters by name, case aside");
    ap_set_query(&p, "zelda");
    CHECK(items(&p) == 4, "and by series");
    ap_set_query(&p, "sandy");
    CHECK(items(&p) == 0 && p.sel < 0 && ap_step(&p, 1.4, AP_A) == AP_NONE, "nothing matches: nothing to pick");
    ap_step(&p, 1.5, 0); ap_set_query(&p, "archer");
    CHECK(ap_step(&p, 1.6, AP_A) == AP_PICK && ap_selected(&p) == 0x0100000003530902ull && p.phase == AP_SETTLE, "A picks the selected amiibo");
    CHECK(ap_blocks_input(&p), "the game waits until A is let go");
    CHECK(ap_step(&p, 1.7, AP_A) == AP_NONE && p.phase == AP_SETTLE, "A still held: settling");
    CHECK(ap_step(&p, 1.8, 0) == AP_NONE && p.phase == AP_IDLE && !ap_blocks_input(&p), "let go: the game has its input");
    ap_remember(&p, 0x0100000003530902ull);
    // Opened again with A still held from the game: that A does not pick
    ap_open(&p, AP_A);
    CHECK(p.query[0] == 0 && p.rows[0].header && !strcmp(p.rows[0].title, "Recent") && !strcmp(sel_name(&p), "Link - Archer"), "reopened: the last picked first and selected");
    CHECK(ap_step(&p, 2.0, AP_A) == AP_NONE && p.phase == AP_OPEN, "an A held when it opens does not pick");
    ap_step(&p, 2.1, 0);
    CHECK(ap_step(&p, 2.2, AP_A | AP_B) == AP_CANCEL && p.phase == AP_SETTLE, "A and B at once: B wins");
    ap_step(&p, 2.3, 0);
    ap_remember(&p, 0x01030000024f0902ull); ap_remember(&p, 0x0100000003530902ull);
    CHECK(p.nrecent == 2 && p.recent[0] == 0x0100000003530902ull && p.recent[1] == 0x01030000024f0902ull, "recent: newest first, no repeats");
    ap_open(&p, 0); ap_close(&p);
    CHECK(p.phase == AP_IDLE, "closed by the keyboard or mouse with no button held: input back at once");
    ap_free(&p);
    // A game with none of its own amiibo lists every amiibo
    f = tmpfile(); fputs("0x0438000103000502\tSandy\tAnimal Crossing\t1\t0\n0x0000000000000002\tMario\tSuper Mario\t0\t0\n", f); rewind(f);
    memset(&p, 0, sizeof p); ap_load(&p, f); fclose(f); ap_open(&p, 0);
    CHECK(items(&p) == 2 && ap_step(&p, 0, AP_Y) == AP_NONE && items(&p) == 2, "no amiibo of this game: all, and Y changes nothing");
    ap_free(&p);
    // A tag made from an ID (amiibo.h): what hle_sdk16.c's dm_amiibo_scan checks and reads
    uint8_t d[AMIIBO_DUMP_SIZE]; amiibo_dump_make(d, 0x01030000024f0902ull, 0x1122334455667788ull);
    CHECK(d[0x0C] == 0xF1 && d[0x0D] == 0x10 && d[0x0E] == 0xFF && d[0x0F] == 0xEE && d[0x5B] == 0x02, "the reader's checks: capability bytes and the model block's last byte");
    CHECK(AMIIBO_DUMP_SIZE >= 520 && AMIIBO_DUMP_SIZE <= 572, "an NTAG215 image's size");
    CHECK(d[0] == 0x04 && d[3] == (0x88 ^ d[0] ^ d[1] ^ d[2]) && d[8] == (d[4] ^ d[5] ^ d[6] ^ d[7]), "UID: NXP's first byte and both check bytes");
    CHECK(amiibo_dump_id(d) == 0x01030000024f0902ull && d[0x11] == 0 && d[0x12] == 0, "the model block is the ID; write counter 0");
    uint8_t d2[AMIIBO_DUMP_SIZE]; amiibo_dump_make(d2, 0x01030000024f0902ull, 0x99aabbccddeeff00ull);
    CHECK(memcmp(d, d2, 8) != 0 && !memcmp(d + 0x54, d2 + 0x54, 8), "another game's image: another UID, the same model");
    // Runs of searches (ap_search_start): the card opens by itself once per run (Animal Crossing's photo studio searches again while the figures are arranged)
    amiibo_pick s; memset(&s, 0, sizeof s);
    CHECK(ap_search_start(&s, 100, AP_RUN_GAP) == 1, "the first search offers the card");
    CHECK(ap_search_start(&s, 400, AP_RUN_GAP) == 0, "StartDetection again without a stop, however late: the same run");
    ap_search_stop(&s, 401);
    CHECK(ap_search_start(&s, 402, AP_RUN_GAP) == 0, "searching again a second after stopping: the same run");
    ap_search_stop(&s, 403); ap_search_stop(&s, 420);
    CHECK(ap_search_start(&s, 412, AP_RUN_GAP) == 0, "a second stop does not move the end: 9 s after it, the same run");
    ap_search_stop(&s, 413);
    CHECK(ap_search_start(&s, 423.5, AP_RUN_GAP) == 1, "more than the gap after the last stop: a new run, the card again");
    ap_search_stop(&s, 424);
    CHECK(ap_search_start(&s, 424.1, 0) == 1, "gap 0: every search after a stop offers it");
    CHECK(ap_search_start(&s, 424.2, 0) == 0, "gap 0: not a second StartDetection without a stop");
    // A card up when the game stops (ap_close_due): closed only after the grace, unless the game searches again first (Breath of the Wild's stop and restart)
    ap_search_stop(&s, 500);
    CHECK(!ap_close_due(&s, 500.5, AP_STOP_GRACE), "half a second after the stop: the card stays");
    CHECK(ap_search_start(&s, 500.6, AP_RUN_GAP) == 0, "the restart is the same run (the card is still up, nothing new opens)");
    CHECK(!ap_close_due(&s, 502, AP_STOP_GRACE), "searching again: the stop's close is not due any more");
    ap_search_stop(&s, 503);
    CHECK(!ap_close_due(&s, 504, AP_STOP_GRACE), "a second stop: still within its grace");
    CHECK(ap_close_due(&s, 504.5, AP_STOP_GRACE), "the grace after the last stop with no new search: the card closes");
    CHECK(ap_close_due(&s, 503, 0), "grace 0: closes at the stop, as before");
    printf("amiibo picker: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
