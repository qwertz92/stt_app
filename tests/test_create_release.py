from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest


def _runs_tests(command):
    return "pytest" in command or "scripts/run_tests.py" in command


def _load_create_release_module():
    root = Path(__file__).resolve().parents[1]
    scripts_dir = root / "scripts"
    script_path = scripts_dir / "create_release.py"
    sys.path.insert(0, str(scripts_dir))
    try:
        spec = importlib.util.spec_from_file_location("create_release", script_path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["create_release"] = module
        spec.loader.exec_module(module)  # type: ignore[attr-defined]
    finally:
        sys.path.remove(str(scripts_dir))
    return module


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_full_release_suite_uses_the_native_test_desktop_only_on_windows(
    tmp_path, monkeypatch, platform
):
    module = _load_create_release_module()
    calls = []
    monkeypatch.setattr(module.sys, "platform", platform)
    monkeypatch.setattr(
        module, "_run", lambda command, **kw: calls.append((command, kw))
    )
    module._run_release_gates(root=tmp_path)
    command, kw = calls[-1]
    suite = (
        ["scripts/run_tests.py", "--", "tests"]
        if platform == "win32"
        else ["-m", "pytest"]
    )
    assert command == [sys.executable, *suite, "-p", "no:cacheprovider"]
    assert kw["root"] == tmp_path
    assert kw["env"]["PYTHONPATH"] == str(tmp_path / "src")


def test_latest_release_version_uses_highest_numeric_tag():
    module = _load_create_release_module()

    latest = module.latest_release_version(["v0.2.9", "v0.3.0", "not-a-release"])

    assert latest.tag == "v0.3.0"


def test_select_release_version_defaults_to_next_patch_after_latest():
    module = _load_create_release_module()
    latest = module.ReleaseVersion.parse("v0.2.1")
    current = module.ReleaseVersion.parse("0.2.1")

    selected = module.select_release_version("", latest=latest, current=current)

    assert selected.tag == "v0.2.2"


def test_select_release_version_defaults_to_unreleased_current_version():
    module = _load_create_release_module()
    latest = module.ReleaseVersion.parse("v0.3.1")
    current = module.ReleaseVersion.parse("0.4.0")

    selected = module.select_release_version("", latest=latest, current=current)

    assert selected.tag == "v0.4.0"


def test_select_release_version_accepts_explicit_v_prefixed_value():
    module = _load_create_release_module()
    latest = module.ReleaseVersion.parse("v0.2.1")
    current = module.ReleaseVersion.parse("0.2.1")

    selected = module.select_release_version("v0.3.0", latest=latest, current=current)

    assert selected.text == "0.3.0"


def test_validate_new_release_version_rejects_existing_tag():
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("v0.2.1")
    latest = module.ReleaseVersion.parse("v0.2.1")

    with pytest.raises(module.CreateReleaseError, match="already exists"):
        module.validate_new_release_version(
            version,
            existing_tags=["v0.2.1"],
            latest=latest,
        )


def test_validate_new_release_version_rejects_lower_version():
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("v0.2.1")
    latest = module.ReleaseVersion.parse("v0.3.0")

    with pytest.raises(module.CreateReleaseError, match="must be higher"):
        module.validate_new_release_version(
            version,
            existing_tags=["v0.3.0"],
            latest=latest,
        )


def test_validate_new_release_version_rejects_current_version_downgrade():
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("v0.3.2")
    latest = module.ReleaseVersion.parse("v0.3.1")
    current = module.ReleaseVersion.parse("0.4.0")

    with pytest.raises(module.CreateReleaseError, match="lower than current"):
        module.validate_new_release_version(
            version,
            existing_tags=["v0.3.1"],
            latest=latest,
            current=current,
        )


def test_validate_new_release_version_accepts_next_patch():
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("v0.2.2")
    latest = module.ReleaseVersion.parse("v0.2.1")

    module.validate_new_release_version(
        version,
        existing_tags=["v0.2.1"],
        latest=latest,
    )


def test_release_rejects_untracked_worktree_files(monkeypatch, tmp_path):
    module = _load_create_release_module()
    captured_command = None

    def fake_git_stdout(command, *, root):
        nonlocal captured_command
        captured_command = command
        assert root == tmp_path
        return "?? untracked.py"

    monkeypatch.setattr(module, "_git_stdout", fake_git_stdout)

    with pytest.raises(module.CreateReleaseError, match="Working tree changes"):
        module._ensure_no_tracked_changes(root=tmp_path)

    assert captured_command == [
        "git",
        "--no-optional-locks",
        "status",
        "--porcelain",
        "--untracked-files=normal",
    ]


# -- the npm audit gate ------------------------------------------------------
#
# 2026-10-10: `create_release.py --version 0.12.1` pushed main and the tag, and
# the "Windows Release" workflow then failed at its `npm audit` step on a sharp
# advisory published since the last merge, leaving a tag with no release. The
# audit asks the live advisory database, so a green push-time run proves
# nothing at tag time; the script now runs the same command before it changes
# or pushes anything. The tests below never reach git: every subprocess call is
# recorded and answered by a fake.

_NPM = "C:/node/npm.CMD"
_REPO_ROOT = Path(__file__).resolve().parents[1]


class _ReleaseRun:
    """Drives `create_release` with every outside effect recorded, none run."""

    def __init__(self, module, monkeypatch, tmp_path, *, audit_exit_code=0, npm=_NPM):
        self.module = module
        self.root = tmp_path
        self.worktree = None
        self.calls: list[list[str]] = []
        self._audit_exit_code = audit_exit_code
        self.head = "a" * 40
        self.base = "b" * 40
        self.tag_object = "c" * 40
        self.version = module.ReleaseVersion.parse("0.12.4")
        self.before = dict.fromkeys(module.RELEASE_METADATA_PATHS, b"before\n")
        self.bumped = dict.fromkeys(module.RELEASE_METADATA_PATHS, b"bumped\n")
        self.committed = self.bumped.copy()
        self.bump_changes = {}
        self.lock_changes = {}
        self.locked_uv = None
        self.gate_changes = {}
        self.candidate_gate_changes = {}
        self.editor_save = None
        self.pytest_pythonpath = None
        self.lock_exit_code = 0
        self.test_exit_code = 0
        self.tag_verify_exit_code = 0
        self.other_commit_paths = ""
        self.tag_target = self.head

        for name, original in self.before.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(original)

        def fake_run(command, **kwargs):
            self.calls.append([str(part) for part in command])
            cwd = kwargs["cwd"]
            if command[:3] == ["git", "worktree", "add"]:
                assert cwd == self.root
                assert command[3] == "--detach"
                assert command[5] == self.base
                self.worktree = Path(command[4])
                for name, contents in self.before.items():
                    file = self.worktree / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(contents)
            elif command[:3] == ["git", "worktree", "remove"]:
                assert cwd == self.root
                assert command[3:] == ["--force", str(self.worktree)]
            else:
                assert cwd == self.worktree
            if command[:2] == ["git", "hash-object"]:
                digest = sha256(kwargs["input"]).hexdigest().encode("ascii")
                return subprocess.CompletedProcess(command, 0, stdout=digest)
            code = self._audit_exit_code if command[1:2] == ["audit"] else 0
            if command[:2] == ["uv", "lock"]:
                for option in ("--directory", "--project"):
                    assert command[command.index(option) + 1] == str(kwargs["cwd"])
                assert command[command.index("--python") + 1] == sys.executable
                assert kwargs["cwd"] != self.root
                if self.locked_uv is not None:
                    (kwargs["cwd"] / "uv.lock").write_bytes(self.locked_uv)
                for name, updated in self.lock_changes.items():
                    (self.root / name).write_bytes(updated)
                code = self.lock_exit_code
            if _runs_tests(command):
                self.pytest_pythonpath = kwargs["env"]["PYTHONPATH"]
                for name, updated in self.gate_changes.items():
                    (self.root / name).write_bytes(updated)
                for name, updated in self.candidate_gate_changes.items():
                    (cwd / name).write_bytes(updated)
                code = self.test_exit_code
            if (
                command[:2] == ["git", "push"]
                and command[-1].endswith("refs/heads/main")
                and self.editor_save is not None
            ):
                self.editor_save()
            if command[:2] == ["git", "commit"]:
                for name, bumped in self.bumped.items():
                    assert (cwd / name).read_bytes() == bumped
            if command[:2] == ["git", "verify-tag"]:
                code = self.tag_verify_exit_code
            # Like the real one: `check=True` turns a non-zero exit into a
            # CalledProcessError, which `main` prints as "Command failed with
            # exit code 1: [...]" instead of the audit message. The failing
            # audit test fails if the call ever stops passing `check=False`.
            if kwargs.get("check") and code != 0:
                raise subprocess.CalledProcessError(code, command)
            return subprocess.CompletedProcess(command, code)

        monkeypatch.setattr(module.subprocess, "run", fake_run)
        monkeypatch.setattr(
            module.shutil, "which", lambda name: npm if name == "npm" else None
        )
        monkeypatch.setattr(
            module, "_ensure_release_branch", lambda **kwargs: self.base
        )
        monkeypatch.setattr(module, "_git_stdout", self.git_stdout)
        monkeypatch.setattr(module, "bump_version", self.bump)
        monkeypatch.setattr(module, "verify_release", self._record("verify"))

    def bump(self, _version, *, root):
        self.calls.append(["<bump>"])
        assert root == self.worktree
        for name, updated in self.bump_changes.items():
            (self.root / name).write_bytes(updated)
        for name, bumped in self.bumped.items():
            path = root / name
            assert path.read_bytes() == self.before[name]
            path.write_bytes(bumped)

    def git_stdout(self, command, *, root):
        if command[:3] == ["git", "--no-optional-locks", "status"]:
            if root == self.root:
                assert command[5:] == []
                return "\n".join(
                    f" M {name}"
                    for name, content in self.before.items()
                    if (root / name).read_bytes() != content
                )
            assert root == self.worktree
            return ""
        assert root == self.worktree
        if command == ["git", "rev-parse", "--show-toplevel"]:
            return str(root)
        if command == ["git", "branch", "--show-current"]:
            return ""
        if command == ["git", "rev-parse", "HEAD"]:
            if any(call[:2] == ["git", "commit"] for call in self.calls):
                return self.head
            return self.base
        if command[:2] == ["git", "ls-tree"]:
            entries = self.before if command[2] == self.base else self.committed
            return "\n".join(
                f"100644 blob {sha256(content).hexdigest()}\t{name}"
                for name, content in entries.items()
            )
        if command[:2] == ["git", "diff-tree"]:
            return self.other_commit_paths
        if command[:2] == ["git", "rev-list"]:
            return f"{self.head} {self.base}"
        if command[:2] == ["git", "rev-parse"]:
            return self.tag_object
        if command[:2] == ["git", "cat-file"]:
            return f"object {self.tag_target}\ntype commit\ntag {self.version.tag}\n"
        pytest.fail(f"Unexpected git command: {command}")

    def _record(self, name):
        def record(*_args, **_kwargs):
            self.calls.append([f"<{name}>"])

        return record

    def release(self, *, skip_tests):
        self.module.create_release(
            version=self.version,
            existing_tags=["v0.12.3"],
            remote="origin",
            skip_tests=skip_tests,
            root=self.root,
        )

    def position_of(self, first_word):
        return next(i for i, call in enumerate(self.calls) if call[0] == first_word)

    def commands_that_change_something(self):
        return [
            call
            for call in self.calls
            if call[0] in {"<bump>", "uv"}
            or (call[0] == "git" and call[1] in {"add", "commit", "push", "tag"})
        ]


@pytest.mark.parametrize("skip_tests", [True, False])
def test_the_release_audits_the_javascript_dependencies_before_changing_anything(
    monkeypatch, tmp_path, skip_tests
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)

    run.release(skip_tests=skip_tests)

    assert [
        _NPM,
        "audit",
        "--omit=dev",
        "--package-lock-only",
        "--audit-level=moderate",
    ] in run.calls
    audit = run.position_of(_NPM)
    assert audit < run.position_of("<bump>")
    assert audit < run.position_of("uv")
    commit = next(
        i for i, call in enumerate(run.calls) if call[:2] == ["git", "commit"]
    )
    assert audit < commit
    assert [
        "git",
        "tag",
        "-s",
        "v0.12.4",
        run.head,
        "-m",
        "Release v0.12.4",
    ] in run.calls
    assert [
        "git",
        "push",
        "--no-follow-tags",
        "origin",
        f"{run.head}:refs/heads/main",
    ] in run.calls
    assert [
        "git",
        "push",
        "--no-follow-tags",
        "origin",
        f"{run.tag_object}:refs/tags/v0.12.4",
    ] in run.calls
    # `--skip-tests` really did skip the suite; only the audit is unconditional.
    assert any(_runs_tests(call) for call in run.calls) is not skip_tests
    assert not run.worktree.exists()
    assert {name: (tmp_path / name).read_bytes() for name in run.before} == run.before


@pytest.mark.parametrize("skip_tests", [True, False])
def test_a_failed_audit_stops_the_release_before_any_change(
    monkeypatch, tmp_path, skip_tests
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path, audit_exit_code=1)

    with pytest.raises(module.CreateReleaseError, match="npm audit failed") as raised:
        run.release(skip_tests=skip_tests)

    assert "Nothing was changed, committed or tagged" in str(raised.value)
    assert run.commands_that_change_something() == []


def test_release_stops_if_a_contributor_stages_a_file_during_tests(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)

    def status(command, *, root):
        if (
            command[:3] == ["git", "--no-optional-locks", "status"]
            and root == tmp_path
            and any(_runs_tests(call) for call in run.calls)
        ):
            assert command[5:] == []
            return "A  contributor.txt"
        return run.git_stdout(command, root=root)

    monkeypatch.setattr(module, "_git_stdout", status)
    with pytest.raises(module.CreateReleaseError, match="Working tree changes"):
        run.release(skip_tests=False)
    assert not any(call[0] == "git" for call in run.commands_that_change_something())


def test_release_refuses_a_new_main_even_if_its_tracking_ref_also_moved(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    revisions = iter([run.base, run.base, run.head])
    monkeypatch.setattr(
        module, "_ensure_release_branch", lambda **kwargs: next(revisions)
    )
    with pytest.raises(module.CreateReleaseError, match="main moved"):
        run.release(skip_tests=False)
    assert not any(call[0] == "git" for call in run.commands_that_change_something())


def test_release_commit_can_only_include_version_files(monkeypatch, tmp_path):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.release(skip_tests=False)
    commit = next(call for call in run.calls if call[:2] == ["git", "commit"])
    assert "--only" in commit
    assert commit[commit.index("--") + 1 :] == module.RELEASE_METADATA_PATHS
    assert [sys.executable, "-m", "ruff", "check", "."] in run.calls
    assert [sys.executable, "-m", "ruff", "format", "--check", "."] in run.calls


@pytest.mark.parametrize("preparation_stage", ["bump", "lock"])
def test_release_preserves_metadata_changed_during_isolated_preparation(
    monkeypatch, tmp_path, preparation_stage
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    name = "pyproject.toml" if preparation_stage == "bump" else "uv.lock"
    contributor_content = b"a contributor's edit\n"
    getattr(run, f"{preparation_stage}_changes")[name] = contributor_content

    with pytest.raises(module.CreateReleaseError, match="Working tree changes"):
        run.release(skip_tests=False)

    assert (tmp_path / name).read_bytes() == contributor_content
    for other, original in run.before.items():
        if other != name:
            assert (tmp_path / other).read_bytes() == original
    assert not any(_runs_tests(call) for call in run.calls)
    assert not any(call[0] == "git" for call in run.commands_that_change_something())


def test_lock_failure_leaves_checkout_metadata_untouched(monkeypatch, tmp_path):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.lock_exit_code = 1
    run.locked_uv = b"an incomplete lockfile\n"

    with pytest.raises(subprocess.CalledProcessError, match=r"uv.*lock"):
        run.release(skip_tests=False)

    for name, original in run.before.items():
        assert (tmp_path / name).read_bytes() == original
    assert not any(_runs_tests(call) for call in run.calls)


def test_candidate_metadata_change_after_preparation_blocks_publication(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.candidate_gate_changes = {"uv.lock": b"changed in candidate during tests\n"}

    with pytest.raises(
        module.CreateReleaseError, match=r"changed during checks: uv\.lock"
    ):
        run.release(skip_tests=False)

    assert {name: (tmp_path / name).read_bytes() for name in run.before} == run.before
    assert not run.worktree.exists()
    assert not any(call[0] == "git" for call in run.commands_that_change_something())


@pytest.mark.parametrize("test_exit_code", [0, 1])
def test_release_preserves_an_edit_to_metadata_during_the_tests(
    monkeypatch, tmp_path, test_exit_code
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.test_exit_code = test_exit_code
    run.gate_changes = {"pyproject.toml": b"a contributor's edit\n"}

    error = (
        subprocess.CalledProcessError if test_exit_code else module.CreateReleaseError
    )
    with pytest.raises(error):
        run.release(skip_tests=False)

    assert (tmp_path / "pyproject.toml").read_bytes() == run.gate_changes[
        "pyproject.toml"
    ]
    assert (tmp_path / "uv.lock").read_bytes() == run.before["uv.lock"]
    assert not run.worktree.exists()
    assert not any(call[0] == "git" for call in run.commands_that_change_something())


@pytest.mark.parametrize("test_exit_code", [0, 1])
def test_release_keeps_an_atomic_editor_save_at_push_or_failure(
    monkeypatch, tmp_path, test_exit_code
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.test_exit_code = test_exit_code
    contributor_content = b"new edit saved by another process\n"
    editor_file = tmp_path / ".pyproject-editor.tmp"
    editor_file.write_bytes(contributor_content)
    target = tmp_path / "pyproject.toml"

    def save():
        assert target.read_bytes() == run.before[target.name]
        editor_file.replace(target)

    if test_exit_code:
        gates = module._run_release_gates

        def save_on_failure(*, root):
            try:
                gates(root=root)
            finally:
                save()

        monkeypatch.setattr(module, "_run_release_gates", save_on_failure)
        with pytest.raises(
            subprocess.CalledProcessError, match=r"pytest|run_tests[.]py"
        ):
            run.release(skip_tests=False)
        assert not any(
            call[0] == "git" for call in run.commands_that_change_something()
        )
    else:
        run.editor_save = save
        run.release(skip_tests=False)
        assert any(
            call[:2] == ["git", "push"] and call[-1] == f"{run.head}:refs/heads/main"
            for call in run.calls
        )

    assert not editor_file.exists()
    assert target.read_bytes() == contributor_content
    assert not run.worktree.exists()


def test_release_tests_use_candidate_sources_without_inherited_pythonpath(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "src"))

    run.release(skip_tests=False)

    assert run.pytest_pythonpath == str(run.worktree / "src")


@pytest.mark.parametrize("arguments", [[], ["--resume-tag", "--version", "0.12.4"]])
def test_release_rejects_git_worktree_overrides_before_git(
    monkeypatch, tmp_path, arguments, capsys
):
    module = _load_create_release_module()
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("unexpected command"),
    )

    with pytest.raises(SystemExit) as raised:
        module.main(arguments)

    assert raised.value.code == 1
    assert "Unset Git repository path overrides" in capsys.readouterr().err


@pytest.mark.parametrize("extra_path", [False, True])
def test_release_rejects_a_different_tree_even_when_the_parent_matches(
    monkeypatch, tmp_path, extra_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    if extra_path:
        run.other_commit_paths = "contributor.txt"
    else:
        run.committed["pyproject.toml"] = b"edited after tests\n"

    with pytest.raises(
        module.CreateReleaseError, match="differs from the checked changes"
    ):
        run.release(skip_tests=False)

    assert any(call[:2] == ["git", "commit"] for call in run.calls)
    assert not any(call[:2] in (["git", "push"], ["git", "tag"]) for call in run.calls)


def test_release_rejects_a_tag_that_was_retargeted_locally(monkeypatch, tmp_path):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.tag_target = run.base

    with pytest.raises(module.CreateReleaseError, match="point directly at"):
        run.release(skip_tests=False)

    pushes = [call for call in run.calls if call[:2] == ["git", "push"]]
    assert len(pushes) == 1 and pushes[0][-1] == f"{run.head}:refs/heads/main"


def test_release_does_not_push_a_tag_that_fails_signature_verification(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.tag_verify_exit_code = 1

    with pytest.raises(subprocess.CalledProcessError, match="verify-tag"):
        run.release(skip_tests=False)

    assert ["git", "verify-tag", run.tag_object] in run.calls
    pushes = [call for call in run.calls if call[:2] == ["git", "push"]]
    assert len(pushes) == 1 and pushes[0][-1] == f"{run.head}:refs/heads/main"


def test_release_can_tag_a_version_already_on_main(monkeypatch, tmp_path):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path)
    run.bumped = run.before.copy()
    run.tag_target = run.base

    run.release(skip_tests=False)

    assert not any(call[:2] == ["git", "commit"] for call in run.calls)
    assert [
        "git",
        "tag",
        "-s",
        run.version.tag,
        run.base,
        "-m",
        "Release v0.12.4",
    ] in run.calls
    assert [
        "git",
        "push",
        "--no-follow-tags",
        "origin",
        f"{run.tag_object}:refs/tags/v0.12.4",
    ] in run.calls


def test_a_missing_npm_stops_the_release_instead_of_skipping_the_audit(
    monkeypatch, tmp_path
):
    module = _load_create_release_module()
    run = _ReleaseRun(module, monkeypatch, tmp_path, npm=None)

    with pytest.raises(module.CreateReleaseError, match="npm was not found on PATH"):
        run.release(skip_tests=True)

    assert run.commands_that_change_something() == []
    assert [call for call in run.calls if "audit" in call] == []


@pytest.mark.parametrize("workflow", ["windows-release.yml", "quality.yml"])
def test_the_audit_is_the_command_both_workflows_run(workflow):
    """quality.yml says its audit "must match the release job's bar": three
    copies of one command drift unless something compares them. The regex
    reads single-line `run: npm audit ...` steps only; an audit moved into a
    multi-line `run: |` block finds nothing and fails the comparison loudly."""
    module = _load_create_release_module()
    text = (_REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")

    commands = re.findall(r"(?m)^\s*run:\s*(npm audit\b.*?)\s*$", text)

    assert commands == ["npm " + " ".join(module.NPM_AUDIT_ARGS)]


def test_release_workflow_publishes_only_on_a_non_deleted_tag_push():
    text = (_REPO_ROOT / ".github/workflows/windows-release.yml").read_text(
        encoding="utf-8"
    )
    for step in (
        "Verify release tag matches project version",
        "Publish GitHub release assets",
    ):
        assert (
            f"- name: {step}\n"
            "        if: github.event_name == 'push' && !github.event.deleted && "
            "startsWith(github.ref, 'refs/tags/v')\n"
        ) in text
    assert text.index('git ls-remote --exit-code --refs origin "refs/tags/$tag"') < (
        text.index("gh release view $tag")
    )
    assert "--verify-tag" in text
    publish = text.split("- name: Publish GitHub release assets", 1)[1]
    assert publish.index('git rev-parse "refs/tags/$tag^{commit}"') < publish.index(
        "if ($tagCommit -ne $builtCommit)"
    )
    assert (
        publish.index(
            "git merge-base --is-ancestor $builtCommit refs/remotes/origin/main"
        )
        < publish.index(
            "Assert-LastExitCode 'Require the release commit to be on main'"
        )
        < publish.index("gh release view $tag")
    )


@pytest.mark.parametrize(
    ("remote_state", "tag_state", "expected_error"),
    [
        ("missing", "valid", None),
        ("operator_edit", "valid", "npm audit failed"),
        ("bad_metadata", "valid", "does not match project metadata"),
        ("same", "valid", None),
        ("same_with_newer_tag", "ancestor", None),
        ("same_with_newer_tag", "off_main", "not on main"),
        ("same_with_newer_tag", "unsigned", "verify-tag"),
        ("same_bad_metadata", "valid", "does not match project metadata"),
        ("different", "valid", "different object"),
        ("advanced_main", "valid", "Remote main"),
        ("synced_descendant", "ancestor", None),
        ("synced_descendant", "off_main", "not on main"),
        ("synced_descendant", "ancestor_query_error", "not on main"),
        ("newer_tag", "valid", "older than existing release"),
        ("newer_tag_during_audit", "valid", "Remote release refs changed"),
        ("main_changed_during_audit", "valid", "Remote release refs changed"),
        ("same_tag_during_audit", "valid", "Remote release refs changed"),
        ("missing", "unsigned", "verify-tag"),
        ("missing", "different_commit", "not on main"),
        ("missing", "different_name", "point directly at"),
        ("missing", "lightweight", "signed annotated tag"),
        ("multiple_urls", "valid", "exactly one push URL"),
        ("unreachable", "valid", "Unable to read remote main and tags"),
    ],
)
def test_retry_reconciles_the_exact_signed_tag_before_any_push(
    monkeypatch, tmp_path, capsys, remote_state, tag_state, expected_error
):
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("0.12.4")
    ref = f"refs/tags/{version.tag}"
    head, tag_object, other_object = "1" * 40, "2" * 40, "3" * 40
    remote_main = other_object if remote_state == "advanced_main" else head
    remote_refs = f"{remote_main}\trefs/heads/main\n"
    matching_tag = remote_state in {"same", "same_with_newer_tag", "same_bad_metadata"}
    if matching_tag:
        remote_refs += f"{tag_object}\t{ref}\n"
    elif remote_state == "different":
        remote_refs += f"{other_object}\t{ref}\n"
    if remote_state in {"newer_tag", "same_with_newer_tag"}:
        remote_refs += f"{other_object}\trefs/tags/v0.12.5\n"
    tagged_commit = (
        other_object
        if tag_state == "different_commit"
        or remote_state in {"synced_descendant", "same_with_newer_tag"}
        else head
    )
    tag_name = "v0.12.3" if tag_state == "different_name" else version.tag
    calls = []
    worktree = None
    metadata = {
        "pyproject.toml": f'[project]\nversion = "{version.text}"\n',
        "uv.lock": f'[[package]]\nname = "stt-app"\nversion = "{version.text}"\n',
        "src/stt_app/__init__.py": f'__version__ = "{version.text}"\n',
        "installer/windows/stt_app.iss": f'#define MyAppVersion "{version.text}"\n',
    }
    push_url = "https://git.example.invalid/push/stt_app"
    push_urls = (
        f"{push_url}\nhttps://second.example.invalid"
        if remote_state == "multiple_urls"
        else push_url
    )

    def fake_run(command, **kwargs):
        nonlocal remote_refs, worktree
        calls.append(command)
        cwd = kwargs["cwd"]
        if command[:3] == ["git", "worktree", "add"]:
            assert cwd == tmp_path
            assert command[3] == "--detach"
            assert command[-1] == tagged_commit
            worktree = Path(command[4])
            for name, content in metadata.items():
                path = worktree / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            if remote_state in {"bad_metadata", "same_bad_metadata"}:
                (worktree / "pyproject.toml").write_text(
                    '[project]\nversion = "0.12.3"\n', encoding="utf-8"
                )
            (worktree / "package-lock.json").write_text("committed", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0)
        if command[:3] == ["git", "worktree", "remove"]:
            assert cwd == tmp_path
            assert command[3:] == ["--force", str(worktree)]
            return subprocess.CompletedProcess(command, 0)
        if command[0] == _NPM:
            assert tuple(command[1:]) == module.NPM_AUDIT_ARGS
            assert not matching_tag
            lock = (cwd / "package-lock.json").read_text(encoding="utf-8")
            # An edit made while the remote is checked removes an advisory
            # from the operator's lockfile but changes nothing in the tag.
            fails = remote_state == "operator_edit" and lock == "committed"
            if remote_state == "newer_tag_during_audit":
                remote_refs += f"{other_object}\trefs/tags/v0.12.5\n"
            elif remote_state == "main_changed_during_audit":
                remote_refs = f"{other_object}\trefs/heads/main\n"
            elif remote_state == "same_tag_during_audit":
                remote_refs += f"{tag_object}\t{ref}\n"
            return subprocess.CompletedProcess(command, int(fails))
        if command[1:2] == ["ls-remote"] and remote_state == "operator_edit":
            (tmp_path / "package-lock.json").write_text("edited", encoding="utf-8")
        if command[:3] == ["git", "merge-base", "--is-ancestor"]:
            assert command[3:] == [tagged_commit, head]
            assert ["git", "verify-tag", tag_object] in calls
            code = {"ancestor": 0, "ancestor_query_error": 128}.get(tag_state, 1)
            return subprocess.CompletedProcess(command, code)
        outputs = {
            ("git", "branch", "--show-current"): "main" if cwd == tmp_path else "",
            ("git", "rev-parse", "HEAD"): head if cwd == tmp_path else tagged_commit,
            ("git", "rev-parse", "--show-toplevel"): str(worktree),
            (
                "git",
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=normal",
            ): "",
            ("git", "rev-parse", "--verify", f"{ref}^{{tag}}"): tag_object,
            ("git", "cat-file", "tag", tag_object): (
                f"object {tagged_commit}\ntype commit\ntag {tag_name}\n"
                "tagger Test <test@example.invalid>\n\nRelease\n"
            ),
            ("git", "remote", "get-url", "--push", "--all", "origin"): push_urls,
            (
                "git",
                "ls-remote",
                "--refs",
                "--",
                push_url,
                "refs/heads/main",
                "refs/tags/v[0-9]*",
            ): remote_refs,
            ("git", "tag", "--list", "v[0-9]*"): "v0.12.4\n",
            ("git", "verify-tag", tag_object): "",
            ("git", "push", "--no-follow-tags", "origin", f"{tag_object}:{ref}"): "",
        }
        should_fail = (
            (tag_state == "unsigned" and command[1:2] == ["verify-tag"])
            or (
                tag_state == "lightweight" and command[1:3] == ["rev-parse", "--verify"]
            )
            or (remote_state == "unreachable" and command[1:2] == ["ls-remote"])
        )
        if should_fail:
            assert kwargs["check"]
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, stdout=outputs[tuple(command)])

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    monkeypatch.setattr(module.shutil, "which", lambda name: _NPM)
    for name, content in metadata.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    root_lock = tmp_path / "package-lock.json"
    root_lock.write_text("committed", encoding="utf-8")

    if expected_error is None:
        module.resume_release_tag(version=version, remote="origin", root=tmp_path)
        if matching_tag:
            assert (
                f"Release tag {version.tag} is already present"
                in capsys.readouterr().out
            )
    else:
        with pytest.raises(
            (
                module.CreateReleaseError,
                module.ReleaseVersionError,
                subprocess.CalledProcessError,
            )
        ) as raised:
            module.resume_release_tag(version=version, remote="origin", root=tmp_path)
        assert expected_error in str(raised.value)

    pushes = [command for command in calls if command[:2] == ["git", "push"]]
    if (remote_state, tag_state) in {
        ("missing", "valid"),
        ("synced_descendant", "ancestor"),
    }:
        if tag_state == "ancestor":
            assert ["git", "merge-base", "--is-ancestor", tagged_commit, head] in calls
            assert worktree is not None
        assert pushes == [
            ["git", "push", "--no-follow-tags", "origin", f"{tag_object}:{ref}"]
        ]
    else:
        assert pushes == []
    if remote_state == "operator_edit":
        assert root_lock.read_text(encoding="utf-8") == "edited"
    if worktree is not None:
        assert not worktree.exists()


def test_release_worktree_accepts_a_unicode_temp_path(monkeypatch, tmp_path):
    module = _load_create_release_module()
    base = "1" * 40
    temp = tmp_path / "Ren\u00e9"
    temp.mkdir()
    temporary_directory = module.TemporaryDirectory
    monkeypatch.setattr(
        module,
        "TemporaryDirectory",
        lambda **kwargs: temporary_directory(**kwargs, dir=temp),
    )

    def fake_run(command, **kwargs):
        if command == ["git", "rev-parse", "--show-toplevel"]:
            raw_path = str(kwargs["cwd"]).encode("utf-8")
            stdout = raw_path.decode(kwargs.get("encoding", "cp1252"))
        elif command == ["git", "rev-parse", "HEAD"]:
            stdout = base
        elif command == ["git", "branch", "--show-current"] or command[:2] == [
            "git",
            "worktree",
        ]:
            stdout = ""
        else:
            pytest.fail(f"Unexpected release Git command {command}")
        return subprocess.CompletedProcess(command, 0, stdout=stdout)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    with module._release_worktree(base, root=tmp_path) as worktree:
        assert worktree.parent.parent == temp.resolve()


def test_resume_flag_requires_an_explicit_version(monkeypatch, capsys):
    module = _load_create_release_module()
    monkeypatch.setattr(
        module, "_run", lambda *args, **kwargs: pytest.fail("unexpected command")
    )

    with pytest.raises(SystemExit) as raised:
        module.main(["--resume-tag"])

    assert raised.value.code == 2
    assert "--resume-tag requires --version" in capsys.readouterr().err


def test_resume_flag_preserves_existing_local_tags_before_reconciling(monkeypatch):
    module = _load_create_release_module()
    calls = []
    monkeypatch.setattr(
        module, "resume_release_tag", lambda **kwargs: calls.append(kwargs)
    )
    monkeypatch.setattr(
        module, "_run", lambda *args, **kwargs: pytest.fail("unexpected command")
    )

    assert module.main(["--resume-tag", "--version", "0.12.4", "--yes"]) == 0
    assert calls == [
        {"version": module.ReleaseVersion.parse("0.12.4"), "remote": "origin"}
    ]


def test_interrupted_tag_push_leaves_tag_in_place_and_prints_retry(
    monkeypatch, tmp_path, capsys
):
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("0.12.4")
    calls = []

    def interrupted_push(command, *, root):
        calls.append(command)
        assert root == tmp_path
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "_run", interrupted_push)

    with pytest.raises(KeyboardInterrupt):
        module._push_release_tag(
            version, "refs/tags/v0.12.4", remote="origin", root=tmp_path
        )

    assert calls == [
        [
            "git",
            "push",
            "--no-follow-tags",
            "origin",
            "refs/tags/v0.12.4:refs/tags/v0.12.4",
        ]
    ]
    assert "--resume-tag --version 0.12.4" in capsys.readouterr().err
