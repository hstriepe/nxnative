# amiibo from a list

This branch, `amiibo` of [hstriepe/nxnative](https://github.com/hstriepe/nxnative), is [seedds/nxnative](https://github.com/seedds/nxnative) `main` plus one feature for Mac apps: when a game asks for an amiibo, a card over the game lists the amiibo it uses, and you pick one. Upstream scans raw `.bin` dumps you already have; here no dump is needed.

## Use

1. Get this branch:

   ```bash
   git clone -b amiibo https://github.com/hstriepe/nxnative.git && cd nxnative
   ```

2. Pack your game as a Mac app, as the [README](../README.md#how-to-play) describes (`--platform mac-app`). An app packed from upstream has to be packed again.
3. In the game, go to where it asks for an amiibo. The card opens by itself; **Amiibo › Scan Amiibo…** (⇧⌘A) opens it again. **Scan Amiibo Dump…** (⌥⇧⌘A) takes a dump of your own figure, as upstream does.

In Breath of the Wild, first turn on **Options › amiibo** in the game, then use the amiibo rune.

How the card works with a controller, the keyboard and the mouse: [Playing, amiibo](playing.md#amiibo-mac). Its settings, among them using an amiibo any number of times and Wolf Link's hearts: [Settings](settings.md#amiibo-picker).

## Games

Played with it: Breath of the Wild 1.9.0, Tears of the Kingdom 1.4.3 and Animal Crossing: New Horizons 3.0.3. The list knows which amiibo other Switch games use, but those games are not tested here. A game the list does not know, such as a Switch 2 edition, still shows every amiibo with Y.

## Pictures

The card shows names only. This repository has no pictures of amiibo, since they are Nintendo's artwork. If you have a folder of your own with pictures named as AmiiboAPI names them (`icon_<first 8 hex digits of the ID>-<last 8>.png`), name it when you pack and the card shows them:

```bash
AMIIBO_IMAGES=/path/to/pictures python3 scripts/build_ipa_from_nsp.py …
```

## Limits

- Mac apps only; not on iPhone or iPad.
- An amiibo from the card is made from its ID. It has no owner, nickname or data from another game, except Wolf Link's hearts in Breath of the Wild.
- It works with this host only. It holds no signature or encrypted data, so it cannot be written to a tag for a real Switch.

## Support

This is a hobby branch, shared as it is, with no promise of support or updates. Report problems with the card in [this fork's issues](https://github.com/hstriepe/nxnative/issues), not upstream. A problem that also happens with upstream's `main` belongs [there](https://github.com/seedds/nxnative/issues).

The names, IDs and game lists come from [AmiiboAPI](https://github.com/N3evin/AmiiboAPI) ([MIT license](../dm/third_party/amiiboapi/LICENSE)). The rest is under upstream's [MIT license](../LICENSE). This project is not affiliated with Nintendo; amiibo is Nintendo's trademark. As with upstream, nothing from any game is in this repository: you need your own game files and keys.
