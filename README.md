# kepub_tools

Kobo kepub  / epub related notes, tools, and scripts


## Tools

You probably don't want any of the tools here, instead checkout:

  * https://github.com/veripublica/kepubverto - EPUB to KEPUB converter for Kobo e-readers. Rust
      * https://veripublica.github.io/kepubverto/ - online converter (runs in browser, locally)
  * https://github.com/pgaskin/kepubify - Fast, standalone EPUB to Kobo EPUB conversion tool. Go
      * https://pgaskin.net/kepubify/try/ - online converter (runs in browser, locally)

Validation and fixing

  * To check a book, use [epubveri](https://github.com/veripublica/epubveri) - Rust
      * https://github.com/w3c/epubcheck - java conformance checker
  * To repair one, [epubsana](https://github.com/veripublica/epubsana).


### epub2kepub

epub2kepub.py

Based on https://github.com/akkana/scripts/blob/master/ebooks/koboize.py - but stdlib and Python 3 + 2 support, not considered robust and missing many basic features (like; compression, XML sanity checks, koboSpan support).

Possible TODO list:

  * option to zero (to some sort of epoch) dates
  * Force order of files stored (e.g. metadata as first file, images at start/end, etc.)
  * class="koboSpan" support
  * change kobo nesting level around
  * sentence support for spans

## Resources

  * https://wiki.mobileread.com/wiki/Kepub
  * https://www.reddit.com/r/kobo/comments/vz3nx6/kepub_vs_epub/
