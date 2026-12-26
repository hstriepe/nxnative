// The amiibo picker (Mac front end, front_mac.m; views in amiibo_pick_mac.h): when the game searches for an amiibo, once per run of searches (hle_sdk16.c front_amiibo_scan, ap_search_start) a card over the game lists
// the amiibo this game uses (the app's dm/amiibo.tsv, pack_app.py), grouped by game series, the last picked first; Y (or the "All amiibo" switch) lists every amiibo instead,
// typing filters by name or series. The controller drives it: up / down (D-pad or left stick, held: repeats) moves, L / R a page, A scans the amiibo (hle_amiibo.c dm_amiibo_scan_id),
// B closes it (the game's own screen stays: it still searches, Amiibo › Scan Amiibo… opens the card again). While it is up the game gets no controller or keyboard input,
// nor until the A or B that closed it is let go. Pure, so tests/t_amiibo_pick.c checks it without a window or a controller. DM_AMIIBO_POPUP=0: the card opens only from the menu.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "amiibo.h"

#define AP_RECENT 6
typedef struct { uint64_t id; char name[64]; char series[48]; int type, game; } ap_entry;
typedef struct { int header; int entry; const char *title; } ap_row;   // header: a series' or "Recent" title row (title), else entry (index into the entries)
typedef enum { AP_IDLE, AP_OPEN, AP_SETTLE } ap_phase;
enum { AP_UP = 1, AP_DOWN = 2, AP_LEFT = 4, AP_RIGHT = 8, AP_A = 16, AP_B = 32, AP_Y = 64, AP_L = 128, AP_R = 256 };
typedef enum { AP_NONE, AP_MOVED, AP_PICK, AP_CANCEL, AP_TOGGLE } ap_action;
#define AP_REPEAT_FIRST 0.35   // a held direction repeats after this
#define AP_REPEAT_EVERY 0.07   // then every this
#define AP_PAGE 8

typedef struct {
    ap_entry *e; int n, ngame;        // every amiibo of the table, ngame of them this game's
    uint64_t recent[AP_RECENT]; int nrecent;
    int all;                          // list every amiibo (always when the game has none of its own)
    char query[64];
    ap_row *rows; int nrows, cap;     // the visible rows
    int sel;                          // the selected row (an amiibo's), -1 when the list is empty
    ap_phase phase;
    unsigned held, armed;             // buttons down at the last step; A, B, Y count only after they were seen up since the card opened
    int dir; double next;             // the held direction (-1 up, 1 down, 0 none) and when it moves again
    int offered, searching; double search_end;   // the card was offered by itself in this run of searches; the game searches (not stopped since); when it last stopped (ap_search_start)
} amiibo_pick;
// A run of searches: the card opens by itself once per run. A game that searches again without stopping, or within this many seconds of stopping, is still in the same run:
// Animal Crossing's photo studio keeps searching while the player arranges the figures and searches again after each one it read, and a card opened each time took the
// controller from the arranging. Amiibo › Scan Amiibo… (⇧⌘A) opens it any time. DM_AMIIBO_POPUP_GAP=<seconds> sets it (0: a new run at every search after a stop)
#define AP_RUN_GAP 10.0
// The game starts searching with nothing on the reader at time now: 1 when the card should open by itself (the first search of a run)
static inline int ap_search_start(amiibo_pick *p, double now, double gap) {
    int same = p->offered && (p->searching || now - p->search_end < gap);
    p->searching = 1;
    if (same) return 0;
    p->offered = 1; return 1;
}
static inline void ap_search_stop(amiibo_pick *p, double now) { if (p->searching) p->search_end = now; p->searching = 0; }
// The game stopped searching while the card was up: it is closed only once the game has not searched again for this long. Breath of the Wild stops and
// starts again at once (Finalize, Initialize, StartDetection) a moment after the card opened, and closing it then left no card for the run (the restart
// came within AP_RUN_GAP), nor for the player's next tries of the rune (2026-12-23, Second Wind). DM_AMIIBO_POPUP_GRACE=<seconds> sets it.
#define AP_STOP_GRACE 1.5
// 1 when a card still up at time now should close: the game stopped searching at least grace seconds ago and has not started again
static inline int ap_close_due(const amiibo_pick *p, double now, double grace) { return !p->searching && now - p->search_end >= grace; }

static inline void ap_free(amiibo_pick *p) { free(p->e); free(p->rows); memset(p, 0, sizeof *p); p->sel = -1; }

// The packed table: "<id>\t<name>\t<game series>\t<type>\t<this game 1/0>" per line, '#' lines are comments. 0 on success
static inline int ap_load(amiibo_pick *p, FILE *f) {
    char line[512]; int cap = 0;
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#') continue;
        size_t k = strlen(line); while (k && (line[k - 1] == '\n' || line[k - 1] == '\r')) line[--k] = 0;
        char *c[5] = {line}; int nc = 1;
        for (char *s = line; *s && nc < 5; s++) if (*s == '\t') { *s = 0; c[nc++] = s + 1; }
        uint64_t id = amiibo_parse_id(c[0]); if (!id || nc < 2) continue;
        if (p->n == cap) { cap = cap ? 2 * cap : 256; ap_entry *ne = realloc(p->e, (size_t)cap * sizeof *ne); if (!ne) return -1; p->e = ne; }
        ap_entry *e = &p->e[p->n++]; memset(e, 0, sizeof *e);
        e->id = id; snprintf(e->name, sizeof e->name, "%s", c[1]);
        snprintf(e->series, sizeof e->series, "%s", nc > 2 ? c[2] : "");
        e->type = nc > 3 ? atoi(c[3]) : 0; e->game = nc > 4 ? atoi(c[4]) != 0 : 0;
        p->ngame += e->game;
    }
    p->sel = -1;
    return 0;
}
static inline int ap_find(const amiibo_pick *p, uint64_t id) { for (int i = 0; i < p->n; i++) if (p->e[i].id == id) return i; return -1; }
static inline int ap_listed(const amiibo_pick *p, const ap_entry *e) {   // shown in the current list (all or this game's) and matching the query
    if (!(p->all || !p->ngame || e->game)) return 0;
    return !p->query[0] || strcasestr(e->name, p->query) || strcasestr(e->series, p->query);
}
static inline void ap_push(amiibo_pick *p, int header, int entry, const char *title) {
    if (p->nrows == p->cap) { int c = p->cap ? 2 * p->cap : 256; ap_row *nr = realloc(p->rows, (size_t)c * sizeof *nr); if (!nr) return; p->rows = nr; p->cap = c; }
    p->rows[p->nrows++] = (ap_row){header, entry, title};
}
// The rows again (after a change of list, query or recent), keeping the selected amiibo when it is still shown, else the first one
static inline void ap_rebuild(amiibo_pick *p) {
    uint64_t keep = p->sel >= 0 && p->sel < p->nrows && !p->rows[p->sel].header ? p->e[p->rows[p->sel].entry].id : 0;
    p->nrows = 0; p->sel = -1;
    if (!p->query[0]) {   // the last picked first, those this list shows
        int any = 0;
        for (int r = 0; r < p->nrecent; r++) { int i = ap_find(p, p->recent[r]); if (i < 0 || !ap_listed(p, &p->e[i])) continue; if (!any++) ap_push(p, 1, -1, "Recent"); ap_push(p, 0, i, NULL); }
    }
    const char *series = NULL;
    for (int i = 0; i < p->n; i++) {
        if (!ap_listed(p, &p->e[i])) continue;
        if (!series || strcmp(series, p->e[i].series)) { series = p->e[i].series; ap_push(p, 1, -1, series[0] ? series : "Other"); }
        ap_push(p, 0, i, NULL);
    }
    for (int r = 0; r < p->nrows && keep && p->sel < 0; r++) if (!p->rows[r].header && p->e[p->rows[r].entry].id == keep) p->sel = r;   // its first row (Recent's, when it is there)
    if (p->sel < 0) for (int r = 0; r < p->nrows; r++) if (!p->rows[r].header) { p->sel = r; break; }
}
static inline void ap_set_query(amiibo_pick *p, const char *q) { snprintf(p->query, sizeof p->query, "%s", q ? q : ""); ap_rebuild(p); }
static inline int ap_toggle_all(amiibo_pick *p) { if (!p->ngame) return 0; p->all = !p->all; ap_rebuild(p); return 1; }   // 0: the game has no list of its own, every amiibo is shown
// Move the selection by d amiibo rows (headers are skipped), stopping at either end; 1 when it moved
static inline int ap_move(amiibo_pick *p, int d) {
    int r = p->sel, moved = 0;
    if (r < 0) return 0;
    while (d) {
        int step = d > 0 ? 1 : -1, n = r + step;
        while (n >= 0 && n < p->nrows && p->rows[n].header) n += step;
        if (n < 0 || n >= p->nrows) break;
        r = n; d -= step; moved = 1;
    }
    p->sel = r;
    return moved;
}
static inline uint64_t ap_selected(const amiibo_pick *p) { return p->sel >= 0 && p->sel < p->nrows && !p->rows[p->sel].header ? p->e[p->rows[p->sel].entry].id : 0; }
// The picked amiibo goes to the top of the recent list
static inline void ap_remember(amiibo_pick *p, uint64_t id) {
    int k = 0; uint64_t r[AP_RECENT]; r[k++] = id;
    for (int i = 0; i < p->nrecent && k < AP_RECENT; i++) if (p->recent[i] != id) r[k++] = p->recent[i];
    memcpy(p->recent, r, sizeof r); p->nrecent = k;
}

// Open: the list as it was last (all or this game's), the query cleared, the last picked selected. buttons: what is held now (does not count until let go)
static inline void ap_open(amiibo_pick *p, unsigned buttons) {
    p->query[0] = 0; p->sel = -1; ap_rebuild(p);
    p->phase = AP_OPEN; p->held = buttons; p->armed = ~buttons & (AP_A | AP_B | AP_Y); p->dir = 0;
}
// One step with the controllers' buttons as they are now (any controller), at time now (seconds, a clock that only goes forward). Called from a timer while the card is up
static inline ap_action ap_step(amiibo_pick *p, double now, unsigned b) {
    ap_action act = AP_NONE;
    unsigned pressed = b & ~p->held;
    p->armed |= ~b & (AP_A | AP_B | AP_Y);
    p->held = b;
    if (p->phase == AP_SETTLE) { if (!(b & (AP_A | AP_B | AP_Y))) p->phase = AP_IDLE; return AP_NONE; }
    if (p->phase != AP_OPEN) return AP_NONE;
    if ((pressed & AP_B) && (p->armed & AP_B)) { p->phase = AP_SETTLE; return AP_CANCEL; }   // with A and B at once the safe one wins
    if ((pressed & AP_A) && (p->armed & AP_A) && ap_selected(p)) { p->phase = AP_SETTLE; return AP_PICK; }
    if ((pressed & AP_Y) && (p->armed & AP_Y) && ap_toggle_all(p)) act = AP_TOGGLE;
    if (pressed & AP_L) act = ap_move(p, -AP_PAGE) ? AP_MOVED : act;
    if (pressed & AP_R) act = ap_move(p, AP_PAGE) ? AP_MOVED : act;
    int dir = (b & AP_UP) && !(b & AP_DOWN) ? -1 : (b & AP_DOWN) && !(b & AP_UP) ? 1 : 0;
    if (dir != p->dir) { p->dir = dir; if (dir) { if (ap_move(p, dir)) act = act ? act : AP_MOVED; p->next = now + AP_REPEAT_FIRST; } }
    else if (dir && now >= p->next) { if (ap_move(p, dir)) act = act ? act : AP_MOVED; p->next = now + AP_REPEAT_EVERY; }
    return act;
}
// The keyboard and the mouse close it at once (their key or click is not the controller's): no settle for the controller's buttons beyond what is held
static inline void ap_close(amiibo_pick *p) { p->phase = p->held & (AP_A | AP_B | AP_Y) ? AP_SETTLE : AP_IDLE; }
static inline int ap_blocks_input(const amiibo_pick *p) { return p->phase != AP_IDLE; }
