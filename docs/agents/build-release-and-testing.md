# Build, release and tooling: design decisions

Binding rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30; history and full measurements are in `docs/learning-log.md` and
git history. Read before changing packaging, release scripts, CI gates, ruff,
diagnostics scripts or test-suite invariants. "Above/below" refers to this
file; "Known limitations" is `docs/agents/known-limitations.md`.

Verbatim pre-condensation text: `git show e608f86:docs/agents/build-release-and-testing.md` (original AGENTS.md: `df2642a`).

- **Line endings**: LF via `.gitattributes`, mirrored by `.editorconfig`.
- **Packaging is layered**: PyInstaller `onedir`, wrapped by Inno Setup;
  Actions builds on demand and publishes only on version tags. `v*` tags match
  `pyproject.toml`'s version and are not older than an existing numeric tag.
  Release with `python scripts/create_release.py` from a clean, current
  `main`; it can tag an already bumped newer version and commits metadata only
  when files changed. Release notes with backticks use a literal PowerShell
  here-string (`@'`). `stt_app-win-x64-setup.exe.sha256` is made after the
  final installer bytes; future Authenticode signing goes before it.
- **Gates**: `.github/workflows/quality.yml` runs Ruff and the suite on
  Windows (`main`, review branches, PRs) plus the locked JS audit on Linux;
  publishing stays in `windows-release.yml`. Release builds:
  `uv sync --locked`, `npm ci`, Ruff, tests, audit; any worktree change is
  rejected; version bumping prepares all edits and rolls back on a failed
  write.
- **Prepare releases in a temporary detached Git worktree.** Audit the
  checked-out lockfile, bump the version, lock dependencies, and run the
  local gates there. Use the caller's Python interpreter and put only the
  candidate's source directory on `PYTHONPATH` for pytest and its children.
  On Windows the local release command runs the candidate's full suite with
  `scripts/run_tests.py -- tests` on a separate native desktop. Keep the
  hosted release and Quality runs interactive for independent coverage.
  Recheck the operator's `main` and clean tree before publishing. Compare
  the candidate commit with the exact base and verified metadata, including
  Git blob IDs and file modes. Push the verified commit by ID, sign an
  annotated tag for it, verify the tag, and push the tag object by ID.
  Remove the temporary worktree on success or failure. Once a bump reaches
  remote `main`, the operator uses `git fetch` and `git merge --ff-only`
  from a clean `main` to update the checkout, including before `--resume-tag`.
  A retry verifies release metadata and audits a missing tag from a detached
  worktree at the signed tag's commit. Decode Git's checkout path as UTF-8
  so a Windows temporary directory with non-ASCII characters works.
- **Keep release tags immutable on the server.** The publishing workflow
  checks that the tag identifies the built commit, that the commit is on the
  fetched `main`, and that the remote tag still names the same object. GitHub's
  release operations use the tag name after those checks. Prevent tag updates
  and deletions through the server-side rules for release tags to close that
  interval. A tag push runs the workflow from the tag's commit, so a commit
  predating the guards cannot apply them. Compare the tag and intended commit
  before a manual push.
- **`create_release.py` runs the workflow's `npm audit` before the
  version bump** (2026-10-17). On 2026-10-10 `--version 0.12.1` pushed `main` and
  the tag, then "Windows Release" failed at `npm audit --omit=dev
  --package-lock-only --audit-level=moderate` on a sharp advisory
  (GHSA-wq5f-xc86-pv6w, fixed by `dc998a9`), leaving a tag with no release.
  The audit asks npm's live advisory database, so its verdict moves with no
  change to the repository: a green push-time run, or a pytest run a minute
  ago, says nothing about it.
  - `_ensure_javascript_audit_passes` checks the candidate worktree before
    the version bump and also runs before retrying a missing tag. It runs
    even with `--skip-tests`.
  - **It fails closed**: a non-zero exit (an advisory, or an unreachable
    advisory database -- npm's output is printed above the message) and an
    `npm` that is not on PATH both stop the release with a message that says
    nothing was changed, committed or tagged. A skipped audit is the gap this
    closes, so a missing npm is never skipped. npm is resolved with
    `shutil.which` (on Windows it is `npm.cmd`, which CreateProcess does not
    find as `npm`).
  - **One command, three copies**: `NPM_AUDIT_ARGS` in the script,
    `windows-release.yml` and `quality.yml`. `tests/test_create_release.py`
    compares all three (`quality.yml`'s own comment already asked for them to
    match) and drives `create_release` with every subprocess faked, so no test
    tags or pushes.
- **A release is dry-run on `main` first and tagged only after that is green**
  (2026-10-17; this is procedure, nothing in `create_release.py` checks it).
  The v0.12.0 build failed at a test that expected a 1026 px dialog on the
  runner's 976 px screen (`docs/agents/testing.md`): the CI runner is a fresh
  VM with a ~1028x749 desktop, so no local run, and no `create_release.py`
  check, can catch that class; only a build on the runner can.
  `windows-release.yml` has `workflow_dispatch` (no inputs) for exactly that.
  What a dispatch run does, read from the YAML:
  - **It runs every step of the tag run** -- locked Python and JavaScript
    installs, `ruff check`, `ruff format --check`, the whole `pytest`, the
    `npm audit`, the Inno Setup install, the portable bundle, the installer
    and its checksum -- on whichever ref it is started on (`gh workflow run
    windows-release.yml --ref main`, then `gh run watch`).
  - **Only a tag push runs the two publication steps**:
    "Verify release tag matches project version" and
    "Publish GitHub release assets". It adds one guarded by
    `github.event_name == 'workflow_dispatch'`: "Upload manual workflow
    artifacts" keeps the ZIP, installer and checksum as the artifact
    `stt_app-windows-release` for three days. So nothing is published and no
    release or tag is created. (The workflow's own comment records the dry
    run for v0.9.0 failing on seven layout tests, run 35378290905.)
  - Use `main` for the release-candidate dry run. A manual dispatch on a
    tag also creates an artifact only. The publish step on a tag push
    verifies that the remote tag exists.
  - On a disposable x64 runner, the manual run installs the pinned v0.17.0
    installer and then that exact candidate in the same folder. It checks
    a synthetic profile in the hosted runner's actual roaming folder. Refuse
    an existing app directory. Check survival before starting the candidate,
    then the running version,
    preserved settings and Gemini migration. The old installer digest comes
    from GitHub release asset 857592168, independently of the download. Keep
    this job read-only and separate from publishing. Both installer scripts
    must check the architecture, GitHub-hosted runner and manual workflow
    event before setup. A local install could replace registration for a
    developer's app even if the files go to a temporary directory.
  - The manual run also installs that exact artifact on a Windows ARM64
    runner. It checks the SHA-256 sum and runs the packaged benchmark worker
    with an explicit ARM64 Node override and with both architectures on PATH.
    The first must explain the mismatch. The second must select x64 Node
    and reach a deliberately malformed local model config after importing
    the bundled runtime. This probe uses neither a cloud key nor a model
    download. GPU inference is outside the probe's scope.
  - The local frozen-bundle check requires the benchmark worker's `done`
    event and a clean exit. Its main pass selects one cached model per
    runtime, using an installed alternative when the preferred model is
    unavailable. An empty, valid inventory covers the scan only and leaves
    inference cases skipped. Its `--node-models` pass counts a device only
    when a case transcribes on that exact requested device. A CPU transcript
    from a WebGPU request does not establish WebGPU coverage. Every uncached
    Node model gets separate `SKIP` rows for WebGPU and CPU.
  - If pushing a signed tag failed, first fast-forward the clean local `main`
    to match the actual push destination. `create_release.py --resume-tag --version`
    verifies the tag's identity and signature. During recovery only, a
    signed target may be an ancestor of the synchronized main commit.
    A failure to establish reachability stops recovery. When the remote is
    missing the tag, reject superseded versions and audit that target before
    pushing. Read the push destination again after the audit and stop if
    `main` or the release refs changed. An identical remote tag can be
    confirmed even after a newer tag lands, after the signature, ancestry and
    metadata checks pass.
    An installer built with `-SkipBundleBuild` requires the
    bundle's manifest with the current version and executable SHA-256.
  - **What it does not cover**: the dry run builds the commit it is started
    on, and `create_release.py` then adds the bump commit (`pyproject.toml`,
    `uv.lock`, `src/stt_app/__init__.py`, the Inno script) on top and tags
    that. Those four files are the only difference unless the version was
    already bumped on `main`; to dry-run exactly the tagged commit, bump on
    `main` first (the manual path in `docs/windows-distribution.md`), run
    the dry run, then `create_release.py` tags the current `main` without a
    commit. The tag-match step is skipped in a dry run; the script runs the
    same check (`verify_release`) before it pushes.
  - **The dry run costs no Actions minutes**: the repository is public
    (checked 2026-10-17 with the unauthenticated GitHub API,
    `"private": false`), and only private repositories consume minutes, so
    there is nothing to ration and no reason to skip it for a small release.
  - Order of a release: `release_check_*.py` scripts, dry run on `main`,
    green, `create_release.py`.
  - **Read the last `quality.yml` run on `main` before the dry run**
    (`gh run list --workflow quality.yml --branch main --limit 1`, 2026-12-09).
    It runs the same suite on the same runner at every push, so a red one
    predicts the dry run's failure 25 minutes earlier. Before v0.17.0 it had
    been red for 31 hours, unread, on layout tests that pass on a large
    screen: the dry run then failed on the same five
    (`docs/learning-log.md`, 2026-12-09). Reproduce such a failure locally
    with the screen patch in `docs/agents/testing.md`.
  - **`release_check_providers.py` is the only check that calls the real
    services** (the provider tests run against fakes), so run it before a
    release after any roster, request-shape or SDK change: one batch
    request per clip for every remote engine that has a key, realtime for
    every remote streaming engine, and `SKIPPED` for an engine without a key.
    Azure and custom checks distinguish a missing endpoint from an unavailable
    key for the saved endpoint. `--engine NAME` limits the run. It uses paid
    quota and reads the user's regions and endpoints from the active profile.
    A missing or damaged primary can use the settings backup. If the primary
    cannot be opened, it may have newer routes, so the check stops before
    reading keys or making requests. Require confirmed absence both in the
    initial check and when selecting a JSON candidate. A newly unavailable
    settings link cannot authorize an old backup. Stop if neither saved
    snapshot is usable, if a profile path cannot be resolved, or if the active
    profile changes during lookup. Read through the resolved directory and
    check its filesystem identity again before using the routes. A junction
    retarget or directory replacement can leave the selected path unchanged.
    A missing `APPDATA` base must have a reachable directory above it. An
    unresolved junction or symlink can make its children appear missing.
    Check for a first save again before using defaults for an unsaved profile.
    No settings file is changed. The owner decides when to run the check.
    `--no-shutdown-probe` skips the separate AssemblyAI upload used to
    check quitting during a batch poll. The diagnostic reads existing
    keyring credentials without migrating them.
    The roster update of 2026-11-24 changed ids and request fields that no
    test could exercise live, so it is the first thing to run.
- **`scripts/setup_node_windows.py`**: numeric `major.minor.patch` only,
  archives verified against `SHASUMS256.txt`, escaping ZIP members rejected.
  Keep all three.
- **Ruff's rule set is written out, never inherited**: `pyproject.toml` names
  every rule and every ignore with its reason (defaults checked almost
  nothing). An upgrade may add findings; it must not silently change the gate.
- **`ruff format --check .` is a gate** (2026-10-01): both workflows run it
  as its own step after `ruff check`, so a step's exit code is its own. The
  whole repository was reformatted once (listed in `.git-blame-ignore-revs`;
  `git config blame.ignoreRevsFile .git-blame-ignore-revs` makes blame skip
  it). Run `ruff format .` before committing; a ruff upgrade that changes the
  style is a reformat commit of its own, added to that file.
- **`scripts/smoke_test.py` must never touch the real settings or move the
  data folder**: `SettingsStore.load` writes and quarantines
  (`*.corrupt.<timestamp>`), so it loads a throwaway copy; the model step
  skips non-`local` engines. Loading a model reaches `appdata_root()` via
  `preload_model` -> `_coordinated_download_if_missing` ->
  `run_coordinated_download` -> `acquire` -> `_acquire_cache_lock` ->
  `_download_lock_dir`, which migrates `tts_app`, so
  `_legacy_data_folder_would_be_moved()` declines the step. Creating a missing
  folder is allowed (refusing would strand a legacy install).
- **A diagnostic reads the file it proved readable** (`usable_path`), not the
  primary that just raised; with unusable settings `--check-model` checks the
  defaults the app will run on, not nothing.
- **Every string a script can print is ASCII**
  (`tests/test_script_output_is_ascii.py`): redirected Windows output is
  cp1252, so other characters raise `UnicodeEncodeError` (crashed
  `--validate-only`) or print as `\uXXXX`, and in-cp1252 ones like an em dash
  show as U+FFFD in UTF-8 logs. Comments and docstrings are exempt, except a
  module docstring in a script that loads `__doc__` at all (e.g.
  `print(__doc__)` in `experiment_native_tray_icon.py`).
