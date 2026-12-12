from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from release_version import (
    REPO_ROOT,
    ReleaseVersion,
    ReleaseVersionError,
    bump_version,
    git_release_tags,
    read_version_files,
    verify_release,
)

from stt_app.persistence import atomic_write_bytes

RELEASE_METADATA_PATHS = [
    "pyproject.toml",
    "uv.lock",
    "src/stt_app/__init__.py",
    "installer/windows/stt_app.iss",
]

# The arguments of the `npm audit` that windows-release.yml runs after the tag
# is pushed (quality.yml runs the same one on every push; a test compares all
# three). The audit asks npm's live advisory database, so its verdict moves
# with no change to the repository: v0.12.1 was tagged and pushed, then the
# workflow failed on a sharp advisory published after the last green push,
# leaving a tag with no release. Running it here, before anything is changed
# or pushed, turns that into an error the script can still recover from.
NPM_AUDIT_ARGS = (
    "audit",
    "--omit=dev",
    "--package-lock-only",
    "--audit-level=moderate",
)


class CreateReleaseError(RuntimeError):
    pass


def latest_release_version(tags: Sequence[str]) -> ReleaseVersion | None:
    versions = []
    for tag in tags:
        try:
            versions.append(ReleaseVersion.parse(tag))
        except ReleaseVersionError:
            continue
    if not versions:
        return None
    return max(versions)


def next_patch_version(version: ReleaseVersion) -> ReleaseVersion:
    return ReleaseVersion(version.major, version.minor, version.patch + 1)


def default_release_version(
    *,
    latest: ReleaseVersion | None,
    current: ReleaseVersion,
) -> ReleaseVersion:
    if latest is None or current > latest:
        return current
    return next_patch_version(latest)


def select_release_version(
    raw_value: str,
    *,
    latest: ReleaseVersion | None,
    current: ReleaseVersion,
) -> ReleaseVersion:
    default_version = default_release_version(latest=latest, current=current)
    value = raw_value.strip()
    if not value:
        return default_version
    return ReleaseVersion.parse(value)


def validate_new_release_version(
    version: ReleaseVersion,
    *,
    existing_tags: Sequence[str],
    latest: ReleaseVersion | None,
    current: ReleaseVersion | None = None,
) -> None:
    if version.tag in existing_tags:
        raise CreateReleaseError(
            f"Release tag {version.tag} already exists. If its push was interrupted, "
            f"use --resume-tag --version {version.text} with the same remote."
        )
    if latest is not None and version <= latest:
        raise CreateReleaseError(
            f"Release version {version.text} must be higher than latest tag "
            f"{latest.tag}."
        )
    if current is not None and version < current:
        raise CreateReleaseError(
            f"Release version {version.text} must not be lower than current "
            f"project version {current.text}."
        )


def create_release(
    *,
    version: ReleaseVersion,
    existing_tags: Sequence[str],
    remote: str,
    skip_tests: bool,
    root: Path = REPO_ROOT,
) -> None:
    base = _ensure_release_branch(root=root, remote=remote)
    _ensure_no_tracked_changes(root=root)
    # Before the bump, so a failure has nothing to restore, and whatever
    # `skip_tests` says: it takes seconds, and no earlier pytest run can stand
    # in for it, because its verdict is today's advisory list, not the code's.
    _ensure_javascript_audit_passes(root=root)
    _require_release_base(base, root=root, remote=remote)
    _ensure_no_tracked_changes(root=root)

    metadata_before = _metadata_snapshot(root=root)
    base_entries = _metadata_tree_entries(base, root=root)
    if (
        _expected_metadata_entries(base_entries, metadata_before, root=root)
        != base_entries
    ):
        raise CreateReleaseError("Release metadata changed before the version bump.")
    expected = _prepare_release_metadata(version, metadata_before, existing_tags)
    _require_release_base(base, root=root, remote=remote)
    _require_metadata_snapshot(metadata_before, root=root)
    _ensure_no_tracked_changes(root=root)
    candidate_entries = _expected_metadata_entries(base_entries, expected, root=root)
    installed: dict[str, bytes] = {}
    try:
        _install_release_metadata(base, metadata_before, expected, installed, root=root)
        if not skip_tests:
            _run([sys.executable, "-m", "ruff", "check", "."], root=root)
            _run([sys.executable, "-m", "ruff", "format", "--check", "."], root=root)
            # No -q: pyproject already sets addopts = "-q", and a second one is
            # -qq, which suppresses the final "N passed" line -- so a run that
            # collected three tests looked exactly like the whole suite.
            # No cache plugin: a release run needs no cache, and a checkout that
            # cannot create `.pytest_cache` printed a PytestCacheWarning into it.
            _run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider"], root=root)
        _require_release_base(base, root=root, remote=remote)
        _ensure_no_tracked_changes(root=root, allow_metadata=True)
        _require_metadata_snapshot(expected, root=root)
        if _has_staged_changes(root=root):
            raise CreateReleaseError("Staged changes appeared during release checks.")
    except BaseException:
        _restore_release_metadata(base, metadata_before, installed, root=root)
        raise

    if candidate_entries != base_entries:
        _commit_release(version=version, root=root)
        candidate = _main_head(root=root)
        parents = _git_stdout(
            ["git", "rev-list", "--parents", "-n", "1", candidate], root=root
        )
        if parents.split() != [candidate, base]:
            raise CreateReleaseError(
                "Local main moved while committing release metadata."
            )
    else:
        candidate = base
        print(
            f"==> Release metadata already matches {version.text}; tagging current main.",
            flush=True,
        )
    _require_candidate_tree(base, candidate, candidate_entries, root=root)
    # Push and tag the same object even if HEAD moves during the network call.
    _run(
        ["git", "push", "--no-follow-tags", remote, f"{candidate}:refs/heads/main"],
        root=root,
    )
    _run(
        ["git", "tag", "-s", version.tag, candidate, "-m", f"Release {version.tag}"],
        root=root,
    )
    tag_object = _release_tag_object(version.tag, candidate, root=root)
    _push_release_tag(version, tag_object, remote=remote, root=root)


def resume_release_tag(
    *,
    version: ReleaseVersion,
    remote: str,
    root: Path = REPO_ROOT,
) -> None:
    head = _main_head(root=root)
    _ensure_no_tracked_changes(root=root)
    tag_ref = f"refs/tags/{version.tag}"
    tag_object = _release_tag_object(version.tag, head, root=root)
    remote_refs = _remote_release_refs(remote, root=root)
    if remote_refs.get("refs/heads/main") != head:
        raise CreateReleaseError(
            f"Remote main at {remote} must match local main before retrying {version.tag}."
        )

    remote_tag = remote_refs.get(tag_ref)
    if remote_tag is not None and remote_tag != tag_object:
        raise CreateReleaseError(
            f"Remote tag {version.tag} at {remote} points to a different object. "
            "Inspect both tags before taking further action."
        )

    remote_tags = [
        ref.removeprefix("refs/tags/")
        for ref in remote_refs
        if ref.startswith("refs/tags/")
    ]
    verify_release(
        version.tag, root=root, released_tags=[*git_release_tags(root), *remote_tags]
    )
    if remote_tag == tag_object:
        print(f"Release tag {version.tag} is already present at {remote}.")
        return

    _ensure_javascript_audit_passes(root=root)
    _push_release_tag(version, tag_object, remote=remote, root=root)
    print(f"Release tag {version.tag} was pushed. GitHub Actions will publish assets.")


def _release_tag_object(tag: str, head: str, *, root: Path) -> str:
    try:
        tag_object = _git_stdout(
            ["git", "rev-parse", "--verify", f"refs/tags/{tag}^{{tag}}"], root=root
        )
    except subprocess.CalledProcessError as exc:
        raise CreateReleaseError(
            f"Release requires the local signed annotated tag {tag}."
        ) from exc
    payload = _git_stdout(["git", "cat-file", "tag", tag_object], root=root)
    if not payload.startswith(f"object {head}\ntype commit\ntag {tag}\n"):
        raise CreateReleaseError(
            f"The existing tag must be named {tag} and point directly at {head}."
        )
    _run(["git", "verify-tag", tag_object], root=root)
    return tag_object


def _remote_release_refs(remote: str, *, root: Path) -> dict[str, str]:
    push_urls = _git_stdout(
        ["git", "remote", "get-url", "--push", "--all", remote], root=root
    ).splitlines()
    if len(push_urls) != 1:
        raise CreateReleaseError(
            f"Tag retry requires exactly one push URL for {remote}."
        )
    try:
        # A remote can have separate fetch and push URLs. Query the one that
        # would receive the tag, without printing its raw URL on failure.
        output = _git_stdout(
            [
                "git",
                "ls-remote",
                "--refs",
                "--",
                push_urls[0],
                "refs/heads/main",
                "refs/tags/v[0-9]*",
            ],
            root=root,
        )
    except subprocess.CalledProcessError as exc:
        raise CreateReleaseError(
            f"Unable to read remote main and tags from the push URL for {remote}."
        ) from exc
    refs = {}
    for line in output.splitlines():
        object_id, reference = line.split("\t", maxsplit=1)
        refs[reference] = object_id
    return refs


def _push_release_tag(
    version: ReleaseVersion, source: str, *, remote: str, root: Path
) -> None:
    try:
        _run(
            [
                "git",
                "push",
                "--no-follow-tags",
                remote,
                f"{source}:refs/tags/{version.tag}",
            ],
            root=root,
        )
    except (subprocess.CalledProcessError, KeyboardInterrupt):
        print(
            f"Tag push for {version.tag} did not finish. Retry with "
            f"--resume-tag --version {version.text} and the same remote.",
            file=sys.stderr,
            flush=True,
        )
        raise


def _main_head(*, root: Path) -> str:
    branch = _git_stdout(["git", "branch", "--show-current"], root=root)
    if branch != "main":
        raise CreateReleaseError(
            f"Release script must run on main, but current branch is {branch!r}."
        )
    return _git_stdout(["git", "rev-parse", "HEAD"], root=root)


def _ensure_release_branch(*, root: Path, remote: str) -> str:
    local_head = _main_head(root=root)
    remote_head = _git_stdout(["git", "rev-parse", f"{remote}/main"], root=root)
    if local_head != remote_head:
        raise CreateReleaseError(
            f"Local main must match {remote}/main before creating a release."
        )
    return local_head


def _require_release_base(base: str, *, root: Path, remote: str) -> None:
    if _ensure_release_branch(root=root, remote=remote) != base:
        raise CreateReleaseError(
            "Local main moved during release checks. Inspect the checkout."
        )


def _ensure_no_tracked_changes(*, root: Path, allow_metadata: bool = False) -> None:
    command = ["git", "status", "--porcelain", "--untracked-files=normal"]
    if allow_metadata:
        command.extend(
            ["--", ".", *(f":(exclude){path}" for path in RELEASE_METADATA_PATHS)]
        )
    status = _git_stdout(command, root=root)
    if status:
        raise CreateReleaseError(
            "Working tree changes are present. Commit, stash, remove, or ignore "
            "them before creating a release."
        )


def _ensure_javascript_audit_passes(*, root: Path) -> None:
    # `shutil.which`, not the bare name: on Windows npm is `npm.cmd`, which
    # CreateProcess does not find by the name `npm`. A missing npm stops the
    # release rather than skipping the audit: a skipped audit is the gap this
    # check exists to close.
    npm = shutil.which("npm")
    if npm is None:
        raise CreateReleaseError(
            "npm was not found on PATH, so the release cannot run the "
            "'npm audit' check that windows-release.yml runs after the tag is "
            "pushed. Install Node.js (it brings npm) or fix PATH, then run the "
            "release again. Nothing was changed, committed or tagged."
        )
    result = _run([npm, *NPM_AUDIT_ARGS], root=root, check=False)
    if result.returncode != 0:
        raise CreateReleaseError(
            f"npm audit failed (exit code {result.returncode}); npm's output is "
            "above. Usually the locked production JavaScript dependencies have "
            "an advisory at or above 'moderate', or the advisory database could "
            "not be reached. windows-release.yml runs the same command after the "
            "tag is pushed and would fail the same way. Nothing was changed, "
            "committed or tagged; fix package-lock.json on main, then run the "
            "release again."
        )


def _has_staged_changes(*, root: Path) -> bool:
    result = subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=root,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise CreateReleaseError(
            f"Unable to inspect staged release changes; git diff exited "
            f"{result.returncode}."
        )
    return result.returncode != 0


def _commit_release(*, version: ReleaseVersion, root: Path) -> None:
    message = (
        f"chore(release): bump version to {version.text}\n\n"
        f"- Align package, lock, and installer metadata for {version.tag}.\n"
    )
    _run(
        ["git", "commit", "--only", "-F", "-", "--", *RELEASE_METADATA_PATHS],
        root=root,
        input_text=message,
    )


def _git_stdout(command: Sequence[str], *, root: Path) -> str:
    result = subprocess.run(
        command,
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _metadata_snapshot(*, root: Path) -> dict[str, bytes]:
    try:
        return {name: (root / name).read_bytes() for name in RELEASE_METADATA_PATHS}
    except OSError as exc:
        raise CreateReleaseError(f"Unable to read release metadata: {exc}") from exc


def _prepare_release_metadata(
    version: ReleaseVersion, before: dict[str, bytes], existing_tags: Sequence[str]
) -> dict[str, bytes]:
    # This project has no uv workspace or local dependency. Its static
    # dependency metadata and the previous lock suffice for `uv lock`.
    with TemporaryDirectory(prefix="stt-release-") as directory:
        root = Path(directory)
        for name, contents in before.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        bump_version(version.text, root=root)
        # Environment overrides for project discovery must not redirect
        # this operation back into the checkout. Reuse our 3.12 interpreter.
        _run(
            [
                "uv",
                "lock",
                "--directory",
                str(root),
                "--project",
                str(root),
                "--python",
                sys.executable,
            ],
            root=root,
        )
        verify_release(version.tag, root=root, released_tags=existing_tags)
        return _metadata_snapshot(root=root)


def _require_metadata_snapshot(expected: dict[str, bytes], *, root: Path) -> None:
    current = _metadata_snapshot(root=root)
    changed = [name for name in expected if current[name] != expected[name]]
    if changed:
        raise CreateReleaseError(
            f"Release metadata changed during checks: {', '.join(changed)}."
        )


def _metadata_tree_entries(commit: str, *, root: Path) -> dict[str, tuple[str, str]]:
    output = _git_stdout(
        ["git", "ls-tree", commit, "--", *RELEASE_METADATA_PATHS], root=root
    )
    entries = {}
    for line in output.splitlines():
        entry, name = line.split("\t", 1)
        mode, _, object_id = entry.split()
        entries[name] = (mode, object_id)
    return entries


def _expected_metadata_entries(
    base_entries: dict[str, tuple[str, str]], contents: dict[str, bytes], *, root: Path
) -> dict[str, tuple[str, str]]:
    entries = {}
    for name, data in contents.items():
        entry = base_entries.get(name)
        if entry is None or entry[0] not in {"100644", "100755"}:
            raise CreateReleaseError(
                f"Expected a tracked, regular release file: {name}."
            )
        result = subprocess.run(
            ["git", "hash-object", f"--path={name}", "--stdin"],
            cwd=root,
            check=True,
            capture_output=True,
            input=data,
        )
        entries[name] = (entry[0], result.stdout.decode("ascii").strip())
    return entries


def _require_candidate_tree(
    base: str, candidate: str, expected: dict[str, tuple[str, str]], *, root: Path
) -> None:
    other_changes = _git_stdout(
        [
            "git",
            "diff",
            "--name-only",
            "--no-renames",
            base,
            candidate,
            "--",
            ".",
            *(f":(exclude){name}" for name in RELEASE_METADATA_PATHS),
        ],
        root=root,
    )
    if other_changes or _metadata_tree_entries(candidate, root=root) != expected:
        raise CreateReleaseError(
            "Release commit differs from the checked changes. Inspect the checkout."
        )


def _install_release_metadata(
    base: str,
    before: dict[str, bytes],
    expected: dict[str, bytes],
    installed: dict[str, bytes],
    *,
    root: Path,
) -> None:
    def install_if_unchanged(staged: Path, destination: Path) -> None:
        name = destination.relative_to(root).as_posix()
        if not _same_release_file(base, destination, before[name], root=root):
            raise CreateReleaseError(
                f"Release metadata changed before installing {name}."
            )
        os.replace(staged, destination)
        installed[name] = expected[name]

    for name, contents in expected.items():
        if before[name] == contents:
            continue
        try:
            atomic_write_bytes(root / name, contents, publish=install_if_unchanged)
        except OSError as exc:
            raise CreateReleaseError(
                f"Unable to install release metadata {name}: {exc}"
            ) from exc


def _same_release_file(base: str, path: Path, contents: bytes, *, root: Path) -> bool:
    return (
        _main_head(root=root) == base
        and not path.is_symlink()
        and path.read_bytes() == contents
    )


def _restore_release_metadata(
    base: str, before: dict[str, bytes], installed: dict[str, bytes], *, root: Path
) -> None:
    """Restore only release edits that still match the bytes written by this run."""
    preserved: list[str] = []

    def restore_if_unchanged(staged: Path, destination: Path) -> None:
        name = destination.relative_to(root).as_posix()
        if _same_release_file(base, destination, installed[name], root=root):
            os.replace(staged, destination)
        else:
            preserved.append(name)

    for name in installed:
        try:
            atomic_write_bytes(root / name, before[name], publish=restore_if_unchanged)
        except (OSError, CreateReleaseError, subprocess.CalledProcessError):
            preserved.append(name)
    if preserved:
        print(
            "Warning: unable to safely restore these release files. "
            "Inspect them before retrying: " + ", ".join(preserved),
            file=sys.stderr,
            flush=True,
        )


def _run(
    command: Sequence[str],
    *,
    root: Path,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    print(f"==> {' '.join(command)}", flush=True)
    return subprocess.run(
        command,
        cwd=root,
        check=check,
        input=input_text,
        text=input_text is not None,
    )


def _prompt_for_version(
    *,
    latest: ReleaseVersion | None,
    current: ReleaseVersion,
) -> ReleaseVersion:
    default_version = default_release_version(latest=latest, current=current)
    latest_label = latest.tag if latest is not None else "none"
    print(f"Latest release tag: {latest_label}")
    print(f"Current project version: {current.text}")
    raw_value = input(f"New release version [{default_version.text}]: ")
    return select_release_version(raw_value, latest=latest, current=current)


def _confirm_release(version: ReleaseVersion, *, resume_tag: bool = False) -> None:
    action = (
        "Retry pushing existing release tag"
        if resume_tag
        else "Create, commit, push, tag, and publish"
    )
    answer = input(f"{action} {version.tag}? Type 'yes' to continue: ")
    if answer.strip().lower() != "yes":
        raise CreateReleaseError("Release canceled.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create a tagged stt_app release from main.",
    )
    parser.add_argument(
        "--version",
        help="Release version like 0.2.2 or v0.2.2. Omit for interactive prompt.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt. Intended for deliberate automation only.",
    )
    parser.add_argument(
        "--skip-tests",
        action="store_true",
        help=(
            "Skip ruff and pytest before committing the release bump. "
            "The npm audit still runs."
        ),
    )
    parser.add_argument(
        "--resume-tag",
        action="store_true",
        help="Retry an interrupted tag push. Requires an explicit --version.",
    )
    parser.add_argument(
        "--remote",
        default="origin",
        help="Git remote to fetch and push. Defaults to origin.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.resume_tag:
            if not args.version:
                parser.error("--resume-tag requires --version")
            version = ReleaseVersion.parse(args.version)
            if not args.yes:
                _confirm_release(version, resume_tag=True)
            resume_release_tag(version=version, remote=args.remote)
            return 0
        _run(["git", "fetch", "--tags", args.remote], root=REPO_ROOT)
        tags = git_release_tags()
        latest = latest_release_version(tags)
        current = ReleaseVersion.parse(read_version_files().pyproject)
        if args.version:
            version = select_release_version(
                args.version, latest=latest, current=current
            )
            latest_label = latest.tag if latest is not None else "none"
            print(f"Latest release tag: {latest_label}")
            print(f"Selected release version: {version.text}")
        else:
            version = _prompt_for_version(latest=latest, current=current)
        validate_new_release_version(
            version,
            existing_tags=tags,
            latest=latest,
            current=current,
        )
        if not args.yes:
            _confirm_release(version)
        create_release(
            version=version,
            existing_tags=tags,
            remote=args.remote,
            skip_tests=args.skip_tests,
        )
    except (CreateReleaseError, ReleaseVersionError) as exc:
        parser.exit(1, f"{exc}\n")
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"Command failed with exit code {exc.returncode}: {exc.cmd}\n")
    print("")
    print(f"Release {version.tag} was pushed. GitHub Actions will publish assets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
