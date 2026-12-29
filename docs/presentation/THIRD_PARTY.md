# Third-party material in this deck

No JavaScript libraries are vendored: the engine and motion library are plain CSS and Web Animations.

## Fonts

All fonts are static instances made from google/fonts (commit 5bb28733, 9 Nov 2026) with fontTools and renamed.
Renaming keeps them clear of any Reserved Font Name, so they are permitted modified versions under SIL OFL 1.1.

| File | Source family | License |
|---|---|---|
| `fonts/ArchivoDeckHead.woff2`, `fonts/ArchivoDeckFigure.woff2` | Archivo (wght 780 / wdth 75, wght 820 / wdth 62) | SIL OFL 1.1, `fonts/OFL-Archivo.txt` |
| `fonts/AtkinsonHyperlegibleNext-Regular.woff2`, `-Bold.woff2` | Atkinson Hyperlegible Next (wght 400 / 700) | SIL OFL 1.1, `fonts/OFL-Atkinson.txt` |
| `fonts/KademSahaHead-Regular.woff2`, `fonts/KademSahaBody-Regular.woff2`, `-Bold.woff2` | IBM Plex Sans Condensed | SIL OFL 1.1, `fonts/OFL-IBMPlexSansCondensed.txt` |
| `fonts/KademSahaMono-Regular.woff2`, `-Bold.woff2` | IBM Plex Mono | SIL OFL 1.1, `fonts/OFL-IBMPlexMono.txt` |
| `fonts/KademSismoHead-Regular.woff2` | Spectral | SIL OFL 1.1, `fonts/OFL-Spectral.txt` |

## Images

`media/*.jpg` were generated for this project with Higgsfield (owner's account, 28 Nov 2026), then resized, cropped
and saved as JPEG. They are generated illustrations, not photographs, and show no real person.

| File | Generation |
|---|---|
| `media/g1-a.jpg` | G1-a |
| `media/g2-a.jpg` | G2-a |
| `media/g3-skyline.jpg` | crop of a G-series image (city skyline strip) |
| `media/g5-wave.jpg` | crop of G5-a (seismograph wave) |
| `media/g6-a.jpg` | G6-a (derived from G1-a) |

## Reuse outside the deck

`docs/assets/hero.jpg` and `docs/assets/hero-phone.jpg` (README) are built from `media/g1-a.jpg` and set in Spectral and
IBM Plex. The README diagrams `docs/assets/*.svg` carry their text as outlines of the same fonts; no font file is embedded.
