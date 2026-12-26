#!/usr/bin/env python3
"""The amiibo table (dm/games/amiibo.tsv) and each app's cut of it (dm/amiibo.tsv in the app, pack_app.py), for the amiibo picker (dm/host/hle_amiibo.c) and its picker
(dm/host/amiibo_pick.h).

    amiibo_table.py build <amiibo.json> <games_info.json> [-o dm/games/amiibo.tsv]   # the table from AmiiboAPI's database (N3evin/AmiiboAPI, database/), as Ryujinx ships it
    amiibo_table.py title <title ID> [-o <file>]                                       # one game's cut, as the packer writes it

The table: one amiibo per line, "<id>\\t<name>\\t<game series>\\t<type>\\t<Switch title IDs, comma-separated>", sorted by game series and name; the IDs are base
games' (…000). An app's cut has every amiibo, its last column 1 for those the game uses ("<id>\\t<name>\\t<game series>\\t<type>\\t<1 or 0>"): the picker lists those
first and every amiibo on request. dm/games/amiibo_presets.tsv changes a game's list: "<title ID>\\t+|-\\t<amiibo ID or series:<game series>>" adds or removes amiibo
(an amiibo a game accepts though AmiiboAPI does not list it for the game, or a list trimmed to what matters).
Pictures: with AMIIBO_IMAGES=<folder of AmiiboAPI's images/icon_*.png> the packer also puts a 160-pixel copy of each amiibo's picture into the app (dm/amiibo/, thumbnails()),
which the picker shows; the pictures are Nintendo's artwork and stay out of this repository."""
import argparse, json, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = HERE.parent / 'games' / 'amiibo.tsv'
PRESETS = HERE.parent / 'games' / 'amiibo_presets.tsv'
SOURCE = '# From AmiiboAPI (github.com/N3evin/AmiiboAPI), MIT license: dm/third_party/amiiboapi/LICENSE'
HEADER = '# amiibo: id\tname\tgame series\ttype (0 figure, 1 card, 2 yarn, 3 band, 4 block)\tSwitch title IDs (base games) that use it'


def base_title(t):
    """A title ID's base game: an update (…800) or DLC's base, 16 hex digits, upper case"""
    t = t.strip().upper()
    if t.startswith('0X'): t = t[2:]
    if len(t) != 16 or any(c not in '0123456789ABCDEF' for c in t): raise ValueError(f'not a title ID: {t}')
    return t[:13] + '000'


def clean(s):
    return ' '.join(str(s).replace('\t', ' ').split())


def build(amiibo_json, games_json):
    """Rows (id, name, game series, type, titles) from AmiiboAPI's amiibo.json (names; its game_series map) and games_info.json (each amiibo's Switch games)"""
    db, games = json.loads(Path(amiibo_json).read_text()), json.loads(Path(games_json).read_text())
    series = {int(k, 16): v for k, v in db.get('game_series', {}).items()}
    rows = []
    for k, v in db['amiibos'].items():
        i = int(k, 16)
        titles = set()
        for g in games.get('amiibos', {}).get(k, {}).get('gamesSwitch', []):
            for t in g.get('gameID', []):
                try: titles.add(base_title(t))
                except ValueError: pass
        rows.append((f'0x{i:016x}', clean(v['name']), clean(series.get(i >> 52, '')), (i >> 32) & 0xff, ','.join(sorted(titles))))
    # Two amiibo of one name (Zelda of Super Smash Bros. and of Breath of the Wild): the amiibo series (the ID's seventh byte) tells them apart
    aseries = {int(k, 16): v for k, v in db.get('amiibo_series', {}).items()}
    seen = {}
    for r in rows: seen[(r[2], r[1])] = seen.get((r[2], r[1]), 0) + 1
    rows = [(r[0], f'{r[1]} ({clean(aseries.get((int(r[0], 16) >> 8) & 0xff, "?"))})' if seen[(r[2], r[1])] > 1 else r[1], r[2], r[3], r[4]) for r in rows]
    rows.sort(key=lambda r: (r[2].casefold() or '~', r[1].casefold(), r[0]))
    return rows


def read_table(path=TABLE):
    rows = []
    for ln in Path(path).read_text().splitlines():
        if not ln or ln.startswith('#'): continue
        c = ln.split('\t')
        rows.append((c[0], c[1], c[2], int(c[3]), c[4] if len(c) > 4 else ''))
    return rows


def write_table(rows, path):
    Path(path).write_text('\n'.join([SOURCE, HEADER] + ['\t'.join(map(str, r)) for r in rows]) + '\n')


def presets(title, path=PRESETS):
    """This game's lines of the presets file: [(sign, selector)]"""
    out = []
    if not Path(path).is_file(): return out
    for ln in Path(path).read_text().splitlines():
        if not ln.strip() or ln.startswith('#'): continue
        c = [x.strip() for x in ln.split('\t')]
        if len(c) >= 3 and c[1] in '+-' and base_title(c[0]) == title: out.append((c[1], c[2]))
    return out


def for_title(title, table=TABLE, presets_path=PRESETS):
    """The app's cut: every amiibo, marked 1 when the game uses it (the table's titles, then the presets in order)"""
    title = base_title(title)
    rows = read_table(table)
    use = {r[0]: title in r[4].split(',') for r in rows}
    for sign, sel in presets(title, presets_path):
        if sel.startswith('series:'): hit = [r[0] for r in rows if r[2].casefold() == sel[7:].strip().casefold()]
        else: hit = [f'0x{int(sel, 16):016x}']
        for i in hit:
            if i in use: use[i] = sign == '+'
    lines = [f'# amiibo for {title}: id\tname\tgame series\ttype\tthis game (1) or another (0)']
    lines += ['\t'.join([r[0], r[1], r[2], str(r[3]), '1' if use[r[0]] else '0']) for r in rows]
    return '\n'.join(lines) + '\n', sum(use.values())


THUMB = 160   # pixels, the longer side: the picker draws them at up to 120 points on a 2x screen


def image_name(i):
    """AmiiboAPI's picture of an amiibo: icon_<first 8 hex digits>-<last 8>.png"""
    return f'icon_{i[2:10]}-{i[10:18]}.png'


def thumbnails(src, ids, size=THUMB):
    """Small copies of the pictures of these amiibo (0x… IDs) in src (AmiiboAPI's images folder), made once into src/.thumbs<size>/ with sips and kept there; the paths of those found"""
    src = Path(src); cache = src / f'.thumbs{size}'; cache.mkdir(exist_ok=True)
    out, todo = [], []
    for i in ids:
        s, t = src / image_name(i), cache / image_name(i)
        if not s.is_file(): continue
        if not t.is_file() or t.stat().st_mtime < s.stat().st_mtime: todo.append(s)
        out.append(t)
    for k in range(0, len(todo), 200):
        batch = todo[k:k + 200]
        if subprocess.run(['sips', '-Z', str(size), *map(str, batch), '--out', str(cache)], capture_output=True).returncode:
            for f in batch:   # one file sips cannot read stops the batch: each again alone; a WebP named .png (AmiiboAPI has a few) read under its own extension; a bad one left out
                if (cache / f.name).is_file() and (cache / f.name).stat().st_mtime >= f.stat().st_mtime: continue
                if not subprocess.run(['sips', '-Z', str(size), str(f), '--out', str(cache)], capture_output=True).returncode: continue
                ok = False
                if f.read_bytes()[:4] == b'RIFF':
                    w = cache / (f.stem + '.webp'); shutil.copyfile(f, w)
                    ok = not subprocess.run(['sips', '-s', 'format', 'png', '-Z', str(size), str(w), '--out', str(cache / f.name)], capture_output=True).returncode
                    w.unlink()
                if not ok: print(f'amiibo picture not readable, left out: {f}', file=sys.stderr)
    return [t for t in out if t.is_file()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build'); b.add_argument('amiibo_json'); b.add_argument('games_json'); b.add_argument('-o', default=str(TABLE))
    t = sub.add_parser('title'); t.add_argument('title'); t.add_argument('-o')
    a = ap.parse_args(argv)
    if a.cmd == 'build':
        rows = build(a.amiibo_json, a.games_json); write_table(rows, a.o)
        print(f'{a.o}: {len(rows)} amiibo, {sum(1 for r in rows if r[4])} used by a Switch game')
    else:
        text, n = for_title(a.title)
        if a.o: Path(a.o).write_text(text)
        else: sys.stdout.write(text)
        print(f'{base_title(a.title)}: {n} amiibo of its own', file=sys.stderr)


if __name__ == '__main__':
    main()
