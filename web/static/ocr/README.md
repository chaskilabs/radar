# OCR for /para-ti (scanned PDFs and photos of a CV)

tesseract.js, self-hosted. Loaded only when a dropped file needs OCR (a PDF page without a text layer, or a
JPG/PNG/WEBP image). Everything runs in the visitor's browser: the image never leaves the page; the scripts,
the WebAssembly core and the language models are fetched from this same origin (CSP `'self'`, plus
`'wasm-unsafe-eval'` on /para-ti and on the scripts in this folder, see `web/server.py` CSP_WASM).

The page offers OCR only when **every** file below is present (`web/render.py` OCR_FILES / OCR_DIR); otherwise a
scanned PDF or a photo gets a clear message ("todavía no podemos leer CV escaneados ...") and nothing else changes.
This README is not served (`web/server.py` skips it).

Names are fixed (not content-hashed) because the tesseract worker builds the core and language file names itself:
`corePath` is this folder (the worker picks `tesseract-core-simd-lstm.wasm.js` when the browser has WASM SIMD,
else `tesseract-core-lstm.wasm.js`; OEM 1 = LSTM only), `langPath` is this folder (`<lang>.traineddata.gz`,
`gzip: true`), `workerPath` is `worker.min.js` with `workerBlobURL: false` (a blob: worker would need
`worker-src blob:`), `cacheMethod: "none"` (no IndexedDB copy; the browser HTTP cache keeps the files for a day).

| File | Package (pinned) | Source URL | Bytes | SHA-256 |
|---|---|---|---|---|
| tesseract.min.js | tesseract.js 5.1.1 | https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js | 66695 | a8e29918d098b2b06e1012bdaeffb4aec0445c5d5654709023e0bd1f442a80e8 |
| worker.min.js | tesseract.js 5.1.1 | https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/worker.min.js | 123724 | aca1229639fc9907d86f96e825955a2b7c5716d17f3bc3acd71f9c7ab66181fc |
| tesseract-core-simd-lstm.wasm.js | tesseract.js-core 5.1.1 | https://cdn.jsdelivr.net/npm/tesseract.js-core@5.1.1/tesseract-core-simd-lstm.wasm.js | 3938657 | ce20eda9533cbed1e6c2b4276fbae1e0adc61b6754b5513084be601787b457cf |
| tesseract-core-lstm.wasm.js | tesseract.js-core 5.1.1 | https://cdn.jsdelivr.net/npm/tesseract.js-core@5.1.1/tesseract-core-lstm.wasm.js | 3938277 | 8f04aa0cc81e7bde33f80e92fa01a7a665f0b4884d098acf5de9c7104a11dfaa |
| spa.traineddata.gz | @tesseract.js-data/spa 1.0.0 (4.0.0_best_int) | https://cdn.jsdelivr.net/npm/@tesseract.js-data/spa@1.0.0/4.0.0_best_int/spa.traineddata.gz | 2100190 | 40be52f97b5d4eb7460073dc1f94cd546b27150333c0bf854ed7e7132db6bceb |
| eng.traineddata.gz | @tesseract.js-data/eng 1.0.0 (4.0.0_best_int) | https://cdn.jsdelivr.net/npm/@tesseract.js-data/eng@1.0.0/4.0.0_best_int/eng.traineddata.gz | 2952873 | 45b4cb346724ac1774f1c36f42f182b887bcdb28ebe63e6fff90ac41f3fcff91 |
| por.traineddata.gz | @tesseract.js-data/por 1.0.0 (4.0.0_best_int) | https://cdn.jsdelivr.net/npm/@tesseract.js-data/por@1.0.0/4.0.0_best_int/por.traineddata.gz | 1392239 | dacebc1386ddaaf8389f81094236cca0d690897cde693d48cbdaa881c86e2b4c |
| LICENSE-tesseract.js.md | tesseract.js 5.1.1 LICENSE.md (Apache-2.0) | https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/LICENSE.md | 11357 | b40930bbcf80744c86c46a12bc9da056641d722716c378f5659b9e555ef833e1 |
| LICENSE-tesseract-core.txt | tesseract.js-core 5.1.1 LICENSE (Apache-2.0) | https://cdn.jsdelivr.net/npm/tesseract.js-core@5.1.1/LICENSE | 11358 | c6596eb7be8581c18be736c846fb9173b69eccf6ef94c5135893ec56bd92ba08 |

Hashes are of the files as downloaded on 2026-12-04 (checked by the owner against jsDelivr's published hashes).

What a visitor downloads, and when: nothing until a scan or a photo is dropped. Then tesseract.min.js (65 KB),
worker.min.js (121 KB), one core (3.8 MB) and spa + eng models (4.9 MB); por (1.4 MB) only when the first pass
reads as Portuguese. About 9 MB the first time, from the browser cache afterwards.

Licences: tesseract.js and tesseract.js-core are Apache-2.0 (credited on /creditos). Tesseract itself and the
tessdata_best models (converted to integer by tesseract.js-data) are Apache-2.0.
