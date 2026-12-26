"""The amiibo table (dm/tools/amiibo_table.py): built from AmiiboAPI's two files, an app's cut with this game's amiibo marked, the presets, and the committed table's shape."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import amiibo_table as at

DB = {'amiibos': {'0x0100000003530902': {'name': 'Link - Archer'}, '0x01010000000e0002': {'name': 'Zelda'}, '0x0101000003560902': {'name': 'Zelda'},
                  '0x0438000103000502': {'name': 'Sandy'}, '0x0140000003550902': {'name': 'Guardian'}},
      'game_series': {'0x010': 'The Legend of Zelda', '0x014': 'The Legend of Zelda', '0x043': 'Animal Crossing'},   # the ID's first 10 bits as three hex digits (0x01000… → 0x010)
      'amiibo_series': {'0x00': 'Super Smash Bros.', '0x09': 'Legend Of Zelda', '0x05': 'Animal Crossing'}}
GAMES = {'amiibos': {'0x0100000003530902': {'gamesSwitch': [{'gameName': 'BotW', 'gameID': ['01007EF00011E000', '01007ef00011e800']}]},
                     '0x0101000003560902': {'gamesSwitch': [{'gameName': 'BotW', 'gameID': ['01007EF00011E000']}]},
                     '0x0438000103000502': {'gamesSwitch': [{'gameName': 'ACNH', 'gameID': ['01006F8002326000']}]}}}


class AmiiboTable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = Path(self.tmp.name)
        (d / 'a.json').write_text(json.dumps(DB)); (d / 'g.json').write_text(json.dumps(GAMES))
        self.table, self.presets = d / 'amiibo.tsv', d / 'presets.tsv'
        self.rows = at.build(d / 'a.json', d / 'g.json'); at.write_table(self.rows, self.table)

    def tearDown(self): self.tmp.cleanup()

    def cut(self, title):
        text, n = at.for_title(title, self.table, self.presets)
        return {c[0]: c for c in (ln.split('\t') for ln in text.splitlines() if not ln.startswith('#'))}, n

    def test_build(self):
        by = {r[0]: r for r in self.rows}
        self.assertEqual(by['0x0100000003530902'], ('0x0100000003530902', 'Link - Archer', 'The Legend of Zelda', 0, '01007EF00011E000'))   # an update's ID is its base game's
        self.assertEqual(by['0x0438000103000502'][2:4], ('Animal Crossing', 1))   # a card
        self.assertEqual(by['0x0140000003550902'][4], '')                       # no Switch game
        self.assertEqual(by['0x01010000000e0002'][1], 'Zelda (Super Smash Bros.)')   # one name twice: the amiibo series tells them apart
        self.assertEqual(by['0x0101000003560902'][1], 'Zelda (Legend Of Zelda)')
        self.assertEqual([r[2] for r in self.rows], sorted((r[2] for r in self.rows), key=str.casefold))   # by game series

    def test_cut(self):
        rows, n = self.cut('01007EF00011E800')   # an update's title ID packs as its base game's
        self.assertEqual(n, 2)
        self.assertEqual(len(rows), len(DB['amiibos']))   # every amiibo is in the app, for "all amiibo"
        self.assertEqual(rows['0x0100000003530902'][4], '1'); self.assertEqual(rows['0x0438000103000502'][4], '0')
        self.assertEqual(self.cut('0100000000010000')[1], 0)   # a game no amiibo lists

    def test_presets(self):
        self.presets.write_text('# title\tsign\tselector\n01007EF00011E000\t+\tseries:The Legend of Zelda\n01007EF00011E000\t-\t0x01010000000e0002\n0100000000010000\t+\t0438000103000502\n')
        rows, n = self.cut('01007EF00011E000')
        self.assertEqual(n, 3)   # the series added, then one taken out again
        self.assertEqual(rows['0x0140000003550902'][4], '1'); self.assertEqual(rows['0x01010000000e0002'][4], '0')
        self.assertEqual(self.cut('0100000000010000')[1], 1)

    def test_committed_table(self):
        """dm/games/amiibo.tsv: five columns, IDs of 16 hex digits, base titles only, no amiibo twice"""
        if not at.TABLE.is_file(): self.skipTest('no table')
        rows = at.read_table(at.TABLE)
        self.assertGreater(len(rows), 800)
        self.assertEqual(len({r[0] for r in rows}), len(rows))
        for r in rows:
            self.assertRegex(r[0], r'^0x[0-9a-f]{16}$'); self.assertTrue(r[1])
            for t in filter(None, r[4].split(',')): self.assertTrue(t.endswith('000'), t)
        text, n = at.for_title('01007EF00011E000')
        self.assertGreaterEqual(n, 20)   # Breath of the Wild's Zelda amiibo


    @unittest.skipUnless(sys.platform == 'darwin', 'sips')
    def test_thumbnails(self):
        """AmiiboAPI's picture made small once into the folder's cache, named as the original; an amiibo without a picture is left out"""
        import struct, zlib
        def png(w, h):
            raw = b''.join(b'\x00' + b'\x80\x40\x20\xff' * w for _ in range(h))
            chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))
            return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
        d = Path(self.tmp.name) / 'images'; d.mkdir()
        self.assertEqual(at.image_name('0x0100000003530902'), 'icon_01000000-03530902.png')
        (d / at.image_name('0x0100000003530902')).write_bytes(png(200, 100))
        out = at.thumbnails(d, ['0x0100000003530902', '0x0140000003550902'])
        self.assertEqual([p.name for p in out], ['icon_01000000-03530902.png'])
        w, h = struct.unpack('>II', out[0].read_bytes()[16:24])
        self.assertEqual((w, h), (at.THUMB, at.THUMB // 2))
        self.assertEqual(at.thumbnails(d, ['0x0100000003530902']), out)   # made once: the cache is reused


if __name__ == '__main__':
    unittest.main()
