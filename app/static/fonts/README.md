# Fonts

Served from here instead of Google Fonts, so a visitor's phone contacts no third party.

- **Jua** (Woowa Brothers): headings and the Korean word labels. 87 files, split by character; `unicode-range` in `fonts.css` makes a browser download only the ones a page needs.
- **IBM Plex Sans KR**, weights 400 and 600, Latin characters only: English text. Korean sentences use the phone's own Korean font, which saves a download.

The `.woff2` files are Google Fonts' own, unchanged. `fonts.css` is its stylesheet for
`https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+KR:wght@400;600&family=Jua&display=swap`
with the URLs pointed here and the Korean Plex slices left out. The version is in every file name, so the files can be cached forever.

Licences: SIL Open Font License, in `OFL-jua.txt` and `OFL-ibmplexsanskr.txt`.
