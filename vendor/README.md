# Modified Transformers.js 4.3.2

`transformers-4.3.2-cohere-v2.tgz` is a modified build of Hugging Face
Transformers.js under its original Apache-2.0 license. It backports Cohere
Transcribe 2 and Nano from [PR #1995](https://github.com/huggingface/transformers.js/pull/1995)
and keeps the older audio preparation helper's calling convention.

- Release commit `028721487d55aac3c7f6bad8d87d1b3511a1027c`
- PR base `4b8293375878a1032e2fc7ee30739925eca3eca1`
- PR head `2e8e114b990592b9a1ccc229d2d19e27f8121606`
- Archive SHA-256 `eda59b7cc5ca6d59714c4c677a9778474341c0d7106017604b07cc285f691f1c`

Rebuild with Node.js 26.14.0 and npm 12.2.3 on Linux. The script downloads the
pinned sources and pnpm 10.28.1, installs the upstream lockfile, builds the
bundles, generates TypeScript declarations and packs the result. It takes the
path to a fresh build directory.

```bash
timeout 480 bash scripts/build_cohere_transformers.sh ./stt-app-transformers-build
```

A fresh build on Windows-mounted storage under WSL reproduced this archive
byte for byte. Compare the printed SHA-256 with the value above after rebuilding.

The archive carries the upstream license and a modification notice in the
package README. Both files also travel with the installed package in the
Windows bundle.

Switch back to the published package after a release supports `cohere_asr_v2`
and passes the local-model checks. Restore a registry dependency, regenerate
the lockfile and remove the archive and rebuild script in the same change.
