# Fonts

The panel serves its own fonts, so it renders the same on a device with no
internet access and never sends a request to a third party when it opens.

| File | Family | Notes |
|---|---|---|
| `geist.woff2` | Geist | variable, weights 100–900, Latin subset |
| `geist-mono.woff2` | Geist Mono | variable, weights 100–900, Latin subset |

The Latin subset covers ASCII and Latin-1 (accents, ñ, ¿, ¡). Characters outside
it fall back to the system font.

Both are the Geist project's own files, unmodified: <https://github.com/vercel/geist-font>.
They are licensed under the SIL Open Font License 1.1, whose full text is in
[`OFL.txt`](OFL.txt); the copyright notice travels inside each font file's
metadata. This licence covers these two files only, not the rest of the
repository.
