#!/usr/bin/env bash
# Build the temporary stt_app Transformers.js backport in a fresh directory.
set -euo pipefail

if [[ $# != 1 ]]; then
    echo "Usage: $0 PATH_TO_NEW_BUILD_DIRECTORY" >&2
    exit 2
fi
repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
mkdir "$1"
cd "$1"
build_dir=$PWD
upstream=https://codeload.github.com/huggingface/transformers.js/tar.gz
user_agent="stt_app research script"
base=028721487d55aac3c7f6bad8d87d1b3511a1027c
pr_base=4b8293375878a1032e2fc7ee30739925eca3eca1
pr_head=2e8e114b990592b9a1ccc229d2d19e27f8121606
pnpm_version=10.28.1
export npm_config_userconfig="$build_dir/user.npmrc"
export npm_config_globalconfig="$build_dir/global.npmrc"
export npm_config_cache="$build_dir/npm-cache"
export npm_config_user_agent="$user_agent"
export XDG_CACHE_HOME="$build_dir/cache"
export CI=1

download() {
    curl --fail --silent --show-error --retry 2 --max-time 40 --user-agent "$user_agent" "$1" -o "$2"
}

extract_source() {
    mkdir "$1"
    download "$upstream/$2" "$1.tgz"
    tar -xf "$1.tgz" -C "$1" --strip-components=1
}

extract_source base-source "$base"
extract_source merge-base-source "$pr_base"
extract_source head-source "$pr_head"
git diff --no-index --binary -- merge-base-source head-source > upstream.patch || test "$?" -eq 1
# 4.3.2's prepareAudios helper accepts two arguments. Preserve that API.
sed 's/prepareAudios(this, batchedAudio, sampling_rate)/prepareAudios(batchedAudio, sampling_rate)/g' \
    upstream.patch > backport.patch
mkdir pnpm
download "https://registry.npmjs.org/pnpm/-/pnpm-$pnpm_version.tgz" pnpm.tgz
tar -xf pnpm.tgz -C pnpm --strip-components=1

cd base-source
git apply -p2 ../backport.patch
# stt_app's own correction on top of the pull request (vendor/README.md).
git apply -p2 "$repo_root/vendor/cohere-v2-free-unused-cache.patch"
node "$build_dir/pnpm/bin/pnpm.cjs" --filter '@huggingface/transformers...' install \
    --frozen-lockfile --ignore-scripts --store-dir "$build_dir/pnpm-store"
cd packages/transformers
node scripts/build.mjs
node node_modules/typescript/bin/tsc --build --force
cp ../../LICENSE LICENSE
cat > README.md <<'NOTICE'
# Transformers.js 4.3.2 (modified for stt_app)

This Apache-2.0 build backports Cohere Transcribe 2 and Nano from
[Hugging Face Transformers.js PR #1995](https://github.com/huggingface/transformers.js/pull/1995).
The backport keeps the 4.3.2 audio preparation API. One change is stt_app's
own: `getPastKeyValues` in `src/models/modeling_utils.js` frees the encoder
cache outputs that a decoding step returns and generation does not keep.
See LICENSE for the upstream licensing terms.
NOTICE
npm pack --ignore-scripts --pack-destination "$build_dir"
tarball="$build_dir/huggingface-transformers-4.3.2.tgz"
if (( $(wc -c < "$tarball") > 5000000 )); then
    echo "The tarball exceeds 5,000,000 bytes." >&2
    exit 1
fi
mv "$tarball" "$build_dir/transformers-4.3.2-cohere-v2.tgz"
sha256sum "$build_dir/transformers-4.3.2-cohere-v2.tgz"
