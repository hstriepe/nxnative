// The views of the amiibo picker (amiibo_pick.h), drawn over the game's view by front_mac.m in the look of the Home button's prompt (home_quit_mac.h): a dim scrim, a dark card
// with the title, a search field, the list (series headers, the selected amiibo as a cream pill) and the controller's hints. The mouse works too: a click selects, a double
// click scans. Built here alone so it stays out of front_mac.m's way; it needs home_quit_mac.h's helpers.
#pragma once
#import <Cocoa/Cocoa.h>
#include "amiibo_pick.h"

static NSString *ap_type_name(int t) { return t == 1 ? @"card" : t == 2 ? @"yarn" : t == 3 ? @"band" : t == 4 ? @"block" : @""; }

// The selected row: a cream pill, as the prompt's primary action
@interface ApRowView : NSTableRowView @end
@implementation ApRowView
- (void)drawSelectionInRect:(NSRect)r {
    (void)r; [HQ_CREAM setFill];
    [[NSBezierPath bezierPathWithRoundedRect:NSInsetRect(self.bounds, 6, 2) xRadius:self.bounds.size.height / 2 - 2 yRadius:self.bounds.size.height / 2 - 2] fill];
}
- (NSBackgroundStyle)interiorBackgroundStyle { return self.selected ? NSBackgroundStyleEmphasized : NSBackgroundStyleNormal; }
- (BOOL)isEmphasized { return YES; }
@end

@interface ApCard : HqScrim <NSTableViewDataSource, NSTableViewDelegate, NSSearchFieldDelegate>
@property (nonatomic) amiibo_pick *pick;
@property (nonatomic, strong) NSTableView *table;
@property (nonatomic, strong) NSSearchField *search;
@property (nonatomic, strong) NSTextField *count;
@property (nonatomic, copy) NSString *gameName;
@property (nonatomic) CGFloat k;
@property (nonatomic) int syncing;   // the selection is set from the model: not a click
@property (nonatomic, copy) void (^onPick)(uint64_t id);
@property (nonatomic, copy) void (^onChange)(void);
@property (nonatomic, copy) NSString *imageDir;   // the app's dm/amiibo (pack_app.py: icon_<head>-<tail>.png), nil without pictures
@property (nonatomic, strong) NSCache *images;
@property (nonatomic, strong) NSImageView *preview;
@property (nonatomic, strong) NSTextField *previewName, *previewSeries;
- (NSImage *)imageOf:(uint64_t)aid;
- (void)reload;
- (void)syncSelection;
- (void)showPreview;
@end

@implementation ApCard
- (NSInteger)numberOfRowsInTableView:(NSTableView *)t { (void)t; return self.pick->nrows; }
- (BOOL)tableView:(NSTableView *)t isGroupRow:(NSInteger)row { (void)t; return row < self.pick->nrows && self.pick->rows[row].header; }
- (BOOL)tableView:(NSTableView *)t shouldSelectRow:(NSInteger)row { (void)t; return row < self.pick->nrows && !self.pick->rows[row].header; }
- (CGFloat)tableView:(NSTableView *)t heightOfRow:(NSInteger)row { (void)t; return (row < self.pick->nrows && self.pick->rows[row].header ? 30 : self.imageDir ? 52 : 36) * self.k; }
// An amiibo's picture, read when its row first shows (NSCache keeps them; a missing one is remembered as NSNull)
- (NSImage *)imageOf:(uint64_t)aid {
    if (!self.imageDir || !aid) return nil;
    NSNumber *key = @(aid); id cached = [self.images objectForKey:key];
    if (cached) return cached == NSNull.null ? nil : cached;
    NSString *path = [NSString stringWithFormat:@"%@/icon_%08x-%08x.png", self.imageDir, (unsigned)(aid >> 32), (unsigned)aid];
    NSImage *img = [[NSImage alloc] initWithContentsOfFile:path];
    [self.images setObject:img ?: (id)NSNull.null forKey:key];
    return img;
}
- (NSTableRowView *)tableView:(NSTableView *)t rowViewForRow:(NSInteger)row { (void)t; (void)row; return [ApRowView new]; }
- (NSView *)tableView:(NSTableView *)t viewForTableColumn:(NSTableColumn *)col row:(NSInteger)row {
    (void)t; (void)col; CGFloat k = self.k;
    if (row >= self.pick->nrows) return nil;
    ap_row r = self.pick->rows[row];
    if (r.header) {
        NSTextField *h = hq_label([@(r.title ?: "") uppercaseString], 13 * k, NSFontWeightSemibold, [NSColor colorWithWhite:1 alpha:0.45], 0);
        h.alignment = NSTextAlignmentLeft; h.translatesAutoresizingMaskIntoConstraints = YES;
        NSView *v = [NSView new]; h.frame = NSMakeRect(18 * k, 4 * k, 500 * k, 18 * k); [v addSubview:h]; return v;
    }
    const ap_entry *e = &self.pick->e[r.entry]; int sel = row == t.selectedRow;
    NSColor *fg = sel ? HQ_BACKGROUND : NSColor.whiteColor, *dim = sel ? [HQ_BACKGROUND colorWithAlphaComponent:0.6] : [NSColor colorWithWhite:1 alpha:0.45];
    NSTextField *n = hq_label(@(e->name), 18 * k, NSFontWeightMedium, fg, 0), *ty = hq_label(ap_type_name(e->type), 14 * k, NSFontWeightRegular, dim, 0);
    n.alignment = NSTextAlignmentLeft; n.lineBreakMode = NSLineBreakByTruncatingTail; ty.alignment = NSTextAlignmentRight;
    NSView *v = [NSView new]; [v addSubview:n]; [v addSubview:ty];
    CGFloat lead = 22 * k;
    if (self.imageDir) {   // the picture at the row's start
        NSImageView *iv = [NSImageView imageViewWithImage:[self imageOf:e->id] ?: [NSImage new]]; iv.imageScaling = NSImageScaleProportionallyUpOrDown; iv.translatesAutoresizingMaskIntoConstraints = NO;
        [v addSubview:iv];
        [NSLayoutConstraint activateConstraints:@[[iv.leadingAnchor constraintEqualToAnchor:v.leadingAnchor constant:18 * k], [iv.centerYAnchor constraintEqualToAnchor:v.centerYAnchor],
            [iv.widthAnchor constraintEqualToConstant:44 * k], [iv.heightAnchor constraintEqualToConstant:44 * k]]];
        lead = 72 * k;
    }
    [NSLayoutConstraint activateConstraints:@[[n.leadingAnchor constraintEqualToAnchor:v.leadingAnchor constant:lead], [n.centerYAnchor constraintEqualToAnchor:v.centerYAnchor],
        [ty.trailingAnchor constraintEqualToAnchor:v.trailingAnchor constant:-22 * k], [ty.centerYAnchor constraintEqualToAnchor:v.centerYAnchor],
        [n.trailingAnchor constraintLessThanOrEqualToAnchor:ty.leadingAnchor constant:-8 * k]]];
    return v;
}
- (void)tableViewSelectionDidChange:(NSNotification *)n {
    (void)n; NSInteger row = self.table.selectedRow;
    [self.table reloadDataForRowIndexes:[NSIndexSet indexSetWithIndexesInRange:NSMakeRange(0, (NSUInteger)self.pick->nrows)] columnIndexes:[NSIndexSet indexSetWithIndex:0]];   // the text colours follow the pill
    if (self.syncing || row < 0) return;
    self.pick->sel = (int)row; [self showPreview];
}
// The selected amiibo's picture, large, beside the list, with its name and series
- (void)showPreview {
    if (!self.preview) return;
    uint64_t id = ap_selected(self.pick); int i = id ? ap_find(self.pick, id) : -1;
    self.preview.image = [self imageOf:id];
    self.previewName.stringValue = i >= 0 ? @(self.pick->e[i].name) : @"";
    self.previewSeries.stringValue = i >= 0 ? @(self.pick->e[i].series) : @"";
}
- (void)doubleClicked:(id)sender {
    (void)sender; NSInteger row = self.table.clickedRow;
    if (row < 0 || row >= self.pick->nrows || self.pick->rows[row].header) return;
    self.pick->sel = (int)row; if (self.onPick) self.onPick(ap_selected(self.pick));
}
- (void)controlTextDidChange:(NSNotification *)n { (void)n; ap_set_query(self.pick, self.search.stringValue.UTF8String); [self reload]; if (self.onChange) self.onChange(); }
- (void)reload {
    [self.table reloadData]; [self syncSelection];
    int listed = 0; for (int r = 0; r < self.pick->nrows; r++) listed += !self.pick->rows[r].header;
    NSString *which = !self.pick->ngame ? @"every amiibo" : self.pick->all ? @"every amiibo" : [NSString stringWithFormat:@"the amiibo of %@", self.gameName];
    self.count.stringValue = listed ? [NSString stringWithFormat:@"%d of %@", listed, which] : @"No amiibo matches";
}
- (void)syncSelection {
    self.syncing = 1;
    if (self.pick->sel >= 0) { [self.table selectRowIndexes:[NSIndexSet indexSetWithIndex:(NSUInteger)self.pick->sel] byExtendingSelection:NO]; [self.table scrollRowToVisible:self.pick->sel]; }
    else [self.table deselectAll:nil];
    self.syncing = 0;
    [self showPreview];
}
@end

// A hint at the bottom: the controller's glyph and what it does
static NSView *ap_hint(NSString *symbol, NSString *fallback, NSString *label, CGFloat k) {
    NSStackView *s = [NSStackView stackViewWithViews:@[hq_glyph(symbol, fallback, 18 * k, [NSColor colorWithWhite:1 alpha:0.8]), hq_label(label, 15 * k, NSFontWeightMedium, [NSColor colorWithWhite:1 alpha:0.75], 0)]];
    s.spacing = 6 * k; s.translatesAutoresizingMaskIntoConstraints = NO; return s;
}
// The picker over the whole view. Symbols: the controller's own glyphs (GCControllerButtonInput.sfSymbolsName), nil for the plain ones
static ApCard *ap_card_view(NSRect bounds, amiibo_pick *p, NSString *game, NSString *image_dir, NSString *a_symbol, NSString *b_symbol, NSString *y_symbol) {
    CGFloat k = hq_scale(bounds.size);
    ApCard *scrim = [[ApCard alloc] initWithFrame:bounds]; scrim.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    scrim.pick = p; scrim.k = k; scrim.gameName = game; scrim.images = [NSCache new];
    BOOL isDir = NO; if (image_dir && [NSFileManager.defaultManager fileExistsAtPath:image_dir isDirectory:&isDir] && isDir) scrim.imageDir = image_dir;
    scrim.wantsLayer = YES; scrim.layer.backgroundColor = [NSColor colorWithWhite:0 alpha:0.6].CGColor;
    NSTextField *title = hq_label(@"Scan an amiibo", 30 * k, NSFontWeightBold, NSColor.whiteColor, 0);
    scrim.count = hq_label(@"", 16 * k, NSFontWeightRegular, [NSColor colorWithWhite:1 alpha:0.6], 0);
    NSSearchField *search = [NSSearchField new]; search.placeholderString = @"Type to search by name or series"; search.delegate = scrim;
    search.font = [NSFont systemFontOfSize:15 * k]; search.translatesAutoresizingMaskIntoConstraints = NO; search.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    scrim.search = search;
    NSTableView *t = [NSTableView new]; scrim.table = t;
    NSTableColumn *col = [[NSTableColumn alloc] initWithIdentifier:@"amiibo"]; col.resizingMask = NSTableColumnAutoresizingMask; [t addTableColumn:col];
    t.headerView = nil; t.backgroundColor = NSColor.clearColor; t.intercellSpacing = NSMakeSize(0, 2 * k); t.style = NSTableViewStylePlain;
    t.selectionHighlightStyle = NSTableViewSelectionHighlightStyleRegular; t.columnAutoresizingStyle = NSTableViewUniformColumnAutoresizingStyle;
    t.dataSource = scrim; t.delegate = scrim; t.target = scrim; t.doubleAction = @selector(doubleClicked:); t.focusRingType = NSFocusRingTypeNone;
    NSScrollView *sv = [NSScrollView new]; sv.documentView = t; sv.drawsBackground = NO; sv.hasVerticalScroller = YES; sv.autohidesScrollers = YES;
    sv.translatesAutoresizingMaskIntoConstraints = NO; sv.scrollerStyle = NSScrollerStyleOverlay; sv.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    NSStackView *hints = [NSStackView stackViewWithViews:@[ap_hint(a_symbol, @"a.circle", @"Scan", k), ap_hint(b_symbol, @"b.circle", @"Cancel", k)]];
    if (p->ngame) [hints addArrangedSubview:ap_hint(y_symbol, @"y.circle", @"This game / all", k)];
    [hints addArrangedSubview:ap_hint(nil, @"arrow.up.and.down.square", @"L / R  Page", k)];
    hints.spacing = 28 * k; hints.translatesAutoresizingMaskIntoConstraints = NO;
    NSView *middle = sv; CGFloat side = 0;
    if (scrim.imageDir) {   // the list and, beside it, the selected amiibo large
        side = 230 * k;
        NSImageView *pv = [NSImageView new]; pv.imageScaling = NSImageScaleProportionallyUpOrDown; pv.translatesAutoresizingMaskIntoConstraints = NO; scrim.preview = pv;
        scrim.previewName = hq_label(@"", 18 * k, NSFontWeightSemibold, NSColor.whiteColor, 1);
        scrim.previewSeries = hq_label(@"", 14 * k, NSFontWeightRegular, [NSColor colorWithWhite:1 alpha:0.55], 1);
        NSStackView *col = [NSStackView stackViewWithViews:@[pv, scrim.previewName, scrim.previewSeries]];
        col.orientation = NSUserInterfaceLayoutOrientationVertical; col.alignment = NSLayoutAttributeCenterX; col.spacing = 8 * k; col.translatesAutoresizingMaskIntoConstraints = NO;
        [NSLayoutConstraint activateConstraints:@[[pv.widthAnchor constraintEqualToConstant:side - 20 * k], [pv.heightAnchor constraintEqualToConstant:side - 20 * k],
            [col.widthAnchor constraintEqualToConstant:side], [scrim.previewName.widthAnchor constraintLessThanOrEqualToConstant:side], [scrim.previewSeries.widthAnchor constraintLessThanOrEqualToConstant:side]]];
        NSStackView *row = [NSStackView stackViewWithViews:@[sv, col]]; row.alignment = NSLayoutAttributeCenterY; row.spacing = 12 * k; row.translatesAutoresizingMaskIntoConstraints = NO;
        middle = row;
    }
    NSStackView *card = [NSStackView stackViewWithViews:@[title, scrim.count, search, middle, hints]];
    card.orientation = NSUserInterfaceLayoutOrientationVertical; card.alignment = NSLayoutAttributeCenterX; card.spacing = 12 * k;
    [card setCustomSpacing:18 * k afterView:scrim.count]; [card setCustomSpacing:18 * k afterView:middle];
    card.edgeInsets = NSEdgeInsetsMake(32 * k, 32 * k, 26 * k, 32 * k); card.translatesAutoresizingMaskIntoConstraints = NO;
    card.wantsLayer = YES; card.layer.backgroundColor = HQ_SURFACE.CGColor; card.layer.cornerRadius = 28 * k;
    card.layer.borderWidth = 1; card.layer.borderColor = [NSColor colorWithWhite:1 alpha:0.10].CGColor;
    [scrim addSubview:card];
    CGFloat w = 620 * k + side;
    [NSLayoutConstraint activateConstraints:@[[card.centerXAnchor constraintEqualToAnchor:scrim.centerXAnchor], [card.centerYAnchor constraintEqualToAnchor:scrim.centerYAnchor],
        [card.widthAnchor constraintEqualToConstant:w], [card.heightAnchor constraintLessThanOrEqualToAnchor:scrim.heightAnchor multiplier:0.9],
        [search.widthAnchor constraintEqualToConstant:w - 64 * k], [sv.widthAnchor constraintEqualToConstant:620 * k - 40 * k],
        [sv.heightAnchor constraintLessThanOrEqualToConstant:520 * k], [sv.heightAnchor constraintGreaterThanOrEqualToConstant:160 * k]]];
    NSLayoutConstraint *tall = [sv.heightAnchor constraintEqualToConstant:520 * k]; tall.priority = NSLayoutPriorityDefaultLow; tall.active = YES;
    scrim.accessibilityElement = YES; scrim.accessibilityRole = NSAccessibilityGroupRole; scrim.accessibilityLabel = @"Scan an amiibo";
    [scrim reload];
    return scrim;
}
