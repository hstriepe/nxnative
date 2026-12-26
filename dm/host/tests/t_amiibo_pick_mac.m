// The amiibo picker's card (amiibo_pick_mac.h) built and laid out without a window or a controller, with and without pictures: AppKit throws on a broken view tree
// (a stack view's spacing after a view it does not hold crashed the first card with pictures), so building it, laying it out and moving through it must not
#import "../home_quit_mac.h"
#import "../amiibo_pick_mac.h"

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)

static void card(amiibo_pick *p, NSString *pics, const char *what) {
    @try {
        NSView *host = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 1920, 1080)];
        ap_open(p, 0);
        ApCard *c = ap_card_view(host.bounds, p, @"Test Game", pics, nil, nil, nil);
        [host addSubview:c]; [host layoutSubtreeIfNeeded];
        CHECK(c.table.numberOfRows == p->nrows, what);
        for (int i = 0; i < 5; i++) { ap_step(p, i * 0.5, AP_DOWN); ap_step(p, i * 0.5 + 0.25, 0); [c syncSelection]; }
        [host layoutSubtreeIfNeeded];
        ap_set_query(p, "link"); [c reload]; ap_toggle_all(p); [c reload]; [host layoutSubtreeIfNeeded];
        CHECK((pics != nil) == (c.preview != nil), "a preview only with pictures");
        if (pics) CHECK(c.preview.image != nil, "the selected amiibo's picture");
        ap_close(p);
    } @catch (NSException *e) { fails++; fprintf(stderr, "FAIL: %s: %s\n", what, e.reason.UTF8String); }
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        FILE *f = tmpfile();
        fputs("0x0100000003530902\tLink - Archer\tThe Legend of Zelda\t0\t1\n0x01030000024f0902\tMidna & Wolf Link\tThe Legend of Zelda\t0\t1\n"
              "0x0438000103000502\tSandy\tAnimal Crossing\t1\t0\n", f); rewind(f);
        amiibo_pick p; memset(&p, 0, sizeof p); ap_load(&p, f); fclose(f);
        card(&p, nil, "the card without pictures");
        NSString *dir = [NSTemporaryDirectory() stringByAppendingPathComponent:@"t_amiibo_pick_mac"];
        [NSFileManager.defaultManager createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
        NSImage *img = [[NSImage alloc] initWithSize:NSMakeSize(16, 16)]; [img lockFocus]; [NSColor.redColor setFill]; NSRectFill(NSMakeRect(0, 0, 16, 16)); [img unlockFocus];
        NSData *png = [[NSBitmapImageRep imageRepWithData:img.TIFFRepresentation] representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
        for (NSString *n in @[@"icon_01000000-03530902.png", @"icon_01030000-024f0902.png", @"icon_04380001-03000502.png"]) [png writeToFile:[dir stringByAppendingPathComponent:n] atomically:YES];
        card(&p, dir, "the card with pictures");
        [NSFileManager.defaultManager removeItemAtPath:dir error:nil];
        ap_free(&p);
        printf("amiibo picker card: %d checks, %d failed\n", checks, fails);
        return fails != 0;
    }
}
