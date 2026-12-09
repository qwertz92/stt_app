# Modified Transformers.js 4.3.2

`transformers-4.3.2-cohere-v2.tgz` is a modified build of Hugging Face
Transformers.js under its original Apache-2.0 license. It backports Cohere
Transcribe 2 and Nano from [PR #1995](https://github.com/huggingface/transformers.js/pull/1995)
and keeps the older audio preparation helper's calling convention. One
correction is this project's own (below).

- Release commit `028721487d55aac3c7f6bad8d87d1b3511a1027c`
- PR base `4b8293375878a1032e2fc7ee30739925eca3eca1`
- PR head `2e8e114b990592b9a1ccc229d2d19e27f8121606`
- Archive SHA-256 `98a37670ab3c280c77d82b4d94c5560a6eb54eaf01cbe70d6bac06fe8d86c505`

Rebuild with Node.js 26.14.0 and npm 12.2.3 on Linux. The script downloads the
pinned sources and pnpm 10.28.1, applies the pull request and then
`cohere-v2-free-unused-cache.patch`, installs the upstream lockfile, builds the
bundles, generates TypeScript declarations and packs the result. It takes the
path to a fresh build directory.

```bash
timeout 480 bash scripts/build_cohere_transformers.sh ./stt-app-transformers-build
```

A second fresh build on Windows-mounted storage under WSL reproduced this
archive byte for byte (2026-12-09). Compare the printed SHA-256 with the value
above after rebuilding.

The archive carries the upstream license and a modification notice in the
package README. Both files also travel with the installed package in the
Windows bundle.

## This project's correction

`cohere-v2-free-unused-cache.patch` changes `getPastKeyValues` in
`src/models/modeling_utils.js`. The Cohere Transcribe 2 decoders return the
encoder's cache entries in full at every decoding step; the 03-2026 export
returns them empty once the cache exists. Generation keeps the entries of the
first step, and the pull request's code dropped the later ones without
freeing their GPU buffers: 12 MB per step for a 30 s part with Nano. The
patch frees them. Measurements and the test that guards the archive are in
[`docs/agents/local-models-and-downloads.md`](../docs/agents/local-models-and-downloads.md).
`tests/test_vendored_transformers.py` fails when a rebuilt archive lacks the
correction or the lock entry and the checksum above do not match it.

Before switching back to a published release, check whether it or the model
export fixed this (transcribe 300 s, then 60 s again, and compare with the
table there); if not, the patch has to move along.

Switch back to the published package after a release supports `cohere_asr_v2`
and passes the local-model checks. Restore a registry dependency, regenerate
the lockfile and remove the archive and rebuild script in the same change.
