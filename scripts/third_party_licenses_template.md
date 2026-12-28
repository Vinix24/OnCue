# Third-Party Licenses

OnCue uses the following third-party open-source components.
Each retains its original license.

The copy of this list in the source repository is not updated with every release. From 1.1.0 on, the
complete list is in the Mac app: `OnCue.app/Contents/Resources/THIRD_PARTY_LICENSES.md`.

## Vendored components (in `vendor/`)

### whisper.cpp
- **Upstream:** https://github.com/ggml-org/whisper.cpp
- **License:** MIT
- **Copyright:** 2023-2026 The ggml authors
- **Pinned version:** v1.8.4 (`95ea8f9bfb03a15db08a8989966fd1ae3361e20d`)

```text
MIT License

Copyright (c) 2023-2026 The ggml authors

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

### AudioTee
- **Upstream:** https://github.com/makeusabrew/audiotee
- **License:** MIT
- **Copyright:** 2025 Nick Payne
- **Pinned version:** `56ac954369a09318e46b88a6eec33c2d2b0d32a3`
- **Local modification:** the copy in `vendor/audiotee` is locally modified: it adds device-change logging (`DeviceChangeMonitor`, log lines on stderr); the upstream LICENSE file is unchanged.

Note: the upstream pinned commit declares MIT licensing in `README.md` but does not ship a standalone `LICENSE` file.

```text
Copyright (C) 2025 Nick Payne.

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

## Python dependencies

### Key runtime dependencies (required attribution check)

- **WhisperLiveKit**
  - Upstream: https://github.com/QuentinFuxa/WhisperLiveKit
  - License: Apache-2.0
- **silero-vad**
  - Upstream: https://github.com/snakers4/silero-vad
  - License: MIT
- **semantic-router**
  - Upstream: https://github.com/aurelio-labs/semantic-router
  - License: MIT
- **instructor**
  - Upstream: https://github.com/instructor-ai/instructor
  - License: MIT
- **FastAPI**
  - Upstream: https://github.com/fastapi/fastapi
  - License: MIT

### Full Python dependency inventory (auto-generated)

Generated with:

```bash
.venv/bin/python scripts/generate_third_party_licenses.py
```

<!-- GENERATED:PYTHON_DEPENDENCY_INVENTORY -->

## Libraries inside other packages

These libraries come into the Mac app inside a Python package or a program, which does not carry their text.

### PortAudio
- **Upstream:** https://github.com/PortAudio/portaudio
- **License:** MIT
- **Part of:** sounddevice (`libportaudio.dylib`)

```text
/*
 * PortAudio Portable Real-Time Audio Library
 * PortAudio API Header File
 * Latest version available at: http://www.portaudio.com
 *
 * Copyright (c) 1999-2006 Ross Bencina and Phil Burk
 *
 * Permission is hereby granted, free of charge, to any person obtaining
 * a copy of this software and associated documentation files
 * (the "Software"), to deal in the Software without restriction,
 * including without limitation the rights to use, copy, modify, merge,
 * publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so,
 * subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be
 * included in all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
 * EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
 * MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
 * IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR
 * ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
 * WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 */

/*
 * The text above constitutes the entire PortAudio license; however, 
 * the PortAudio community also makes the following non-binding requests:
 *
 * Any person wishing to distribute modifications to the Software is
 * requested to send the modifications to the original developer so that
 * they can be incorporated into the canonical version. It is also 
 * requested that these non-binding requests be included along with the 
 * license above.
 */
```

### JSON for Modern C++
- **Upstream:** https://github.com/nlohmann/json
- **License:** MIT
- **Part of:** whisper.cpp (`whisper-server`) and mlx (`libmlx.dylib`)

```text
MIT License 

Copyright (c) 2013-2022 Niels Lohmann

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

### gguflib
- **Upstream:** https://github.com/antirez/gguf-tools (`8fa6eb65236618e28fd7710a0fba565f7faa1848`)
- **License:** MIT
- **Copyright of `gguflib.h`:** 2024 Salvatore Sanfilippo
- **Part of:** mlx (`libmlx.dylib`)

```text
MIT License

Copyright (c) 2022 Georgi Gerganov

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

## JavaScript dependencies

### Reveal.js
- **Upstream:** https://github.com/hakimel/reveal.js
- **License:** MIT

```text
Copyright (C) 2011-2026 Hakim El Hattab, http://hakim.se, and reveal.js contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

### Reveal.js 5.0.4 (served locally)
- **Location:** `presentation/vendor/reveal.js/` (files from the npm package `reveal.js@5.0.4`, unmodified; license text in `presentation/vendor/reveal.js/LICENSE`)
- **License:** MIT

### Source Sans Pro (bundled with the Reveal.js `black` theme)
- **Location:** `presentation/vendor/reveal.js/dist/theme/fonts/source-sans-pro/` (license text in the `LICENSE` file in that directory)
- **License:** SIL Open Font License 1.1

### Inter (latin subset, weights 400/600/700/900)
- **Upstream:** https://github.com/rsms/inter, taken from the npm package `@fontsource/inter@5.3.0`
- **Location:** `presentation/vendor/inter/` (license text in `OFL.txt`)
- **License:** SIL Open Font License 1.1
- **Copyright:** 2016 The Inter Project Authors

### Hanken Grotesk (latin subset, variable weight)
- **Upstream:** https://github.com/marcologous/hanken-grotesk
- **Location:** `dashboard/assets/fonts/` and embedded in `dashboard/css/shell-tokens.css` (license text in `Hanken-Grotesk-OFL.txt`)
- **License:** SIL Open Font License 1.1
- **Copyright:** 2021 The Hanken Grotesk Project Authors

### Newsreader Italic (latin subset, reduced to weight 465 and optical size 26 to 32)
- **Upstream:** https://github.com/productiontype/Newsreader
- **Location:** `dashboard/assets/fonts/` and embedded in `dashboard/css/shell-tokens.css` (license text in `Newsreader-OFL.txt`)
- **License:** SIL Open Font License 1.1
- **Copyright:** 2020 The Newsreader Project Authors

## Models downloaded at runtime

Speaker-separation models are downloaded on first use and are not part of this repository.
CC-BY-4.0 requires attribution: credit the model authors, name the licence and link to the source.

| Model | License | Source |
|---|---|---|
| `pyannote/speaker-diarization-3.1` | MIT | https://huggingface.co/pyannote/speaker-diarization-3.1 |
| `pyannote/segmentation-3.0` | MIT | https://huggingface.co/pyannote/segmentation-3.0 |
| `pyannote/wespeaker-voxceleb-resnet34-LM` | CC-BY-4.0 | https://huggingface.co/pyannote/wespeaker-voxceleb-resnet34-LM |
| `pyannote/speaker-diarization-community-1` | CC-BY-4.0 | https://huggingface.co/pyannote/speaker-diarization-community-1 |
| sherpa-onnx WeSpeaker VoxCeleb ResNet34 (`wespeaker_en_voxceleb_resnet34.onnx`) | CC-BY-4.0 (follows the VoxCeleb dataset licence) | https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models |
