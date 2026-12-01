from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest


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
        self.calls: list[list[str]] = []
        self._audit_exit_code = audit_exit_code

        def fake_run(command, **kwargs):
            self.calls.append([str(part) for part in command])
            code = self._audit_exit_code if command[1:2] == ["audit"] else 0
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
        monkeypatch.setattr(module, "_ensure_release_branch", self._record("branch"))
        monkeypatch.setattr(module, "_ensure_no_tracked_changes", self._record("clean"))
        monkeypatch.setattr(module, "bump_version", self._record("bump"))
        monkeypatch.setattr(module, "verify_release", self._record("verify"))
        monkeypatch.setattr(module, "_has_staged_changes", lambda **_kwargs: True)

    def _record(self, name):
        def record(*_args, **_kwargs):
            self.calls.append([f"<{name}>"])

        return record

    def release(self, *, skip_tests):
        version = self.module.ReleaseVersion.parse("0.12.4")
        self.module.create_release(
            version=version,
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
    assert audit < run.position_of("git")
    assert ["git", "tag", "-s", "v0.12.4", "-m", "Release v0.12.4"] in run.calls
    assert [
        "git",
        "push",
        "--no-follow-tags",
        "origin",
        "refs/tags/v0.12.4:refs/tags/v0.12.4",
    ] in run.calls
    # `--skip-tests` really did skip the suite; only the audit is unconditional.
    assert any("pytest" in call for call in run.calls) is not skip_tests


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


@pytest.mark.parametrize(
    ("remote_state", "tag_state", "expected_error"),
    [
        ("missing", "valid", None),
        ("same", "valid", None),
        ("different", "valid", "different object"),
        ("advanced_main", "valid", "Remote main"),
        ("newer_tag", "valid", "older than existing release"),
        ("missing", "unsigned", "verify-tag"),
        ("missing", "different_commit", "point directly at"),
        ("missing", "different_name", "point directly at"),
        ("missing", "lightweight", "signed annotated tag"),
        ("multiple_urls", "valid", "exactly one push URL"),
        ("unreachable", "valid", "Unable to read remote main and tags"),
    ],
)
def test_retry_reconciles_the_exact_signed_tag_before_any_push(
    monkeypatch, tmp_path, remote_state, tag_state, expected_error
):
    module = _load_create_release_module()
    version = module.ReleaseVersion.parse("0.12.4")
    ref = f"refs/tags/{version.tag}"
    head, tag_object, other_object = "1" * 40, "2" * 40, "3" * 40
    remote_main = other_object if remote_state == "advanced_main" else head
    remote_refs = f"{remote_main}\trefs/heads/main\n"
    if remote_state in {"same", "different"}:
        remote_tag = tag_object if remote_state == "same" else other_object
        remote_refs += f"{remote_tag}\t{ref}\n"
    if remote_state == "newer_tag":
        remote_refs += f"{other_object}\trefs/tags/v0.12.5\n"
    tagged_commit = other_object if tag_state == "different_commit" else head
    tag_name = "v0.12.3" if tag_state == "different_name" else version.tag
    calls = []
    push_url = "https://git.example.invalid/push/stt_app"
    push_urls = (
        f"{push_url}\nhttps://second.example.invalid"
        if remote_state == "multiple_urls"
        else push_url
    )

    def fake_run(command, **kwargs):
        calls.append(command)
        outputs = {
            ("git", "branch", "--show-current"): "main",
            ("git", "rev-parse", "HEAD"): head,
            ("git", "status", "--porcelain", "--untracked-files=normal"): "",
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
            (_NPM, *module.NPM_AUDIT_ARGS): "",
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
    for name in module.RELEASE_METADATA_PATHS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            {
                "pyproject.toml": f'[project]\nversion = "{version.text}"\n',
                "uv.lock": f'[[package]]\nname = "stt-app"\nversion = "{version.text}"\n',
                "src/stt_app/__init__.py": f'__version__ = "{version.text}"\n',
                "installer/windows/stt_app.iss": f'#define MyAppVersion "{version.text}"\n',
            }[name],
            encoding="utf-8",
        )

    if expected_error is None:
        module.resume_release_tag(version=version, remote="origin", root=tmp_path)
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
    if remote_state == "missing" and tag_state == "valid":
        assert pushes == [
            ["git", "push", "--no-follow-tags", "origin", f"{tag_object}:{ref}"]
        ]
    else:
        assert pushes == []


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
