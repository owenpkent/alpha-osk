# Third-party notices

Alpha-OSK is licensed under the Apache License 2.0 (see [`LICENSE`](LICENSE)
and [`NOTICE`](NOTICE)). It also carries a small
amount of third-party material, listed here with the notices those licences
require.

This file covers material **embedded in the source tree or the shipped
build**. Python dependencies are not repeated here: they are pinned in
`requirements.txt`, enumerated per release in the CycloneDX SBOM that ships
alongside every installer, and retain their own licences.

---

## Feather

Several small controls draw Feather icons. Their path data is embedded verbatim
in the QML ([`qml/Main.qml`](qml/Main.qml) and, for one icon,
[`qml/components/SymbolsWindow.qml`](qml/components/SymbolsWindow.qml)) rather
than bundled as an asset, because it is
fed to a `Canvas` via `ctx.path` (see `qml/components/StrokeIcon.qml`).

- Project: https://github.com/feathericons/feather
- Icons: `clock` (dictation history), `check` (the "Copied" badge),
  `bookmark` (Snippets), `mic` (Dictation), `x` (close buttons)
- Licence: MIT
- Icons in use:
  - `clock`, the dictation history buttons in the suggestion bar and the
    title bar ([`qml/Main.qml`](qml/Main.qml))
  - `check`, the "Copied" badge on a finished dictation
    ([`qml/Main.qml`](qml/Main.qml))
  - `bookmark`, the Snippets buttons in the suggestion bar and the title bar
    ([`qml/Main.qml`](qml/Main.qml))
  - `mic`, the dictation buttons in the suggestion bar and the title bar
    ([`qml/Main.qml`](qml/Main.qml))
  - `x`, the Symbols & Emoji window's close button
    ([`qml/components/SymbolsWindow.qml`](qml/components/SymbolsWindow.qml))

```
The MIT License (MIT)

Copyright (c) 2013-2023 Cole Bemis

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Tabler Icons

The Symbols & Emoji buttons draw Tabler's `alpha`. Its path data is embedded
verbatim in [`qml/Main.qml`](qml/Main.qml), for the same reason as the Feather
icons above.

- Project: https://github.com/tabler/tabler-icons
- Icon: `alpha` (outline), the Symbols & Emoji buttons in the suggestion bar
  and the title bar
- Licence: MIT

```
MIT License

Copyright (c) 2020-2026 Paweł Kuna

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Word lists

The base vocabulary in [`data/`](data/) is derived from the Google 10 000 /
20 000 English word-frequency lists, filtered for explicit content. See
[`docs/WHITEPAPER.md`](docs/WHITEPAPER.md) for how they are used and why no
domain packs ship by default.

The additional spelling vocabulary in
[`data/english-expanded.txt`](data/english-expanded.txt) is a filtered
derivative of Kevin Atkinson's English Speller Database (ESDB, formerly
SCOWL), American English size 60, release 2026.02.25. The source is the
[official plain-wordlist release](https://sourceforge.net/projects/wordlist/files/speller/2026.02.25/wordlist-en_US-2026.02.25.zip/download).
The complete upstream copyright and source notices are retained in
[`data/licenses/ESDB.txt`](data/licenses/ESDB.txt), which is bundled with the
dictionary on all platforms. Its permission grant allows use, modification,
redistribution, and sale with those notices retained.

[`scripts/gen_vocabulary.py`](scripts/gen_vocabulary.py) verifies the source
archive checksum before generating the derivative. It removes uppercase
forms, possessives, unsupported word shapes, already shipped words, and the
slurs named in [`data/slurs.txt`](data/slurs.txt). Profanity is retained and
governed by the suggestion filter instead (seeded from
[`data/explicit_stems.txt`](data/explicit_stems.txt)). All remaining
words are retained; no frequency estimates are inferred from their order.
[`data/english-expanded.manifest`](data/english-expanded.manifest) records the
release, checksum, filtering, and generated count. These words receive one
base count each and do not count as personal learning.

---

## Context seed n-grams

[`data/seed_bigrams.txt`](data/seed_bigrams.txt) and
[`data/seed_trigrams.txt`](data/seed_trigrams.txt) are generated by
[`scripts/gen_seed_ngrams.py`](scripts/gen_seed_ngrams.py) from the *forum
only* language model (20 000-word vocabulary, 3-gram, small) published by
Keith Vertanen and Per Ola Kristensson at
<https://digitalcommons.mtu.edu/mobiletext/3/>, used under the Creative
Commons Attribution 4.0 International licence.

They are a derivative, not a copy: the model is pruned to Alpha-OSK's own
shipped vocabulary, kept to the top five continuations per context, and the
probabilities are converted into 50 counts of base mass per context. Each
generated file records the same provenance in its own header.

Unlike the benchmark sets below, **these files are training data and are
included in the packaged application** (about 2.5 MB together), so the
attribution travels with every release.

The authors ask that use of these resources cite:

> Vertanen, K. and Kristensson, P.O. (2011). "The Imagination of Crowds:
> Conversational AAC Language Modeling using Crowdsourcing and Large Data
> Sources." *Proceedings of the Conference on Empirical Methods in Natural
> Language Processing (EMNLP 2011).*

```
Creative Commons Attribution 4.0 International (CC BY 4.0)
https://creativecommons.org/licenses/by/4.0/

You are free to share and adapt the material for any purpose, even
commercially, provided you give appropriate credit, provide a link to the
licence, and indicate if changes were made.
```

---

## Benchmark evaluation sets

[`scripts/bench/data/`](scripts/bench/data/) contains `aac_dev.txt` and
`aac_test.txt`, the development and test splits of *A Crowdsourced Corpus of
AAC-like Communications* by Keith Vertanen and Per Ola Kristensson
(<https://www.aactext.org/imagine/>), used verbatim under the Creative Commons
Attribution 4.0 International licence.

The authors ask that use of these resources cite:

> Vertanen, K. and Kristensson, P.O. (2011). "The Imagination of Crowds:
> Conversational AAC Language Modeling using Crowdsourcing and Large Data
> Sources." *Proceedings of the Conference on Empirical Methods in Natural
> Language Processing (EMNLP 2011).*

These files are evaluation material for `scripts/bench/ksr.py`. They are not
training data and are not included in the packaged application.

```
Creative Commons Attribution 4.0 International (CC BY 4.0)
https://creativecommons.org/licenses/by/4.0/

You are free to share and adapt the material for any purpose, even
commercially, provided you give appropriate credit, provide a link to the
licence, and indicate if changes were made.
```

---

## ViGEm bus protocol

[`src/platform/padbus_client.py`](src/platform/padbus_client.py) talks to the
ViGEmBus virtual gamepad driver. It restates the driver's user-mode protocol
(the IOCTL codes, the request structures and the button masks) from
`include/ViGEm/km/BusShared.h` in ViGEmClient. No ViGEm source file, library
or driver binary is included in this repository or in the packaged
application; the driver is installed separately.

- Project: https://github.com/nefarius/ViGEmClient
- What is used: the protocol definitions of `BusShared.h`, restated in Python
- Licence: MIT. The copyright line below is the one in `BusShared.h` itself;
  the repository's own `LICENSE` file reads "Copyright (c) 2018 Benjamin
  Höglinger-Stelzer".

The client module was first written for Nimbus Adaptive Controller
(https://github.com/owenpkent/Nimbus-Adaptive-Controller, MIT, same author as
Alpha-OSK) and adopted from there.

```
MIT License

Copyright (c) 2016-2019 Nefarius Software Solutions e.U. and Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Adding to this file

If you embed third-party code, icons, fonts or data, add a section here with
the project, what is used, the licence, and the notice text the licence
requires. Keep the notice verbatim: paraphrasing a licence is not the same as
including it.
