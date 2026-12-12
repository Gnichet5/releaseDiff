"""Real SHA-1 repositories with deterministic commits for integration tests."""

import json
import os
import subprocess
from pathlib import Path

import pytest


class GitRepo:
    def __init__(self, path: Path):
        self.path = path

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=self.path,
            capture_output=True,
            check=True,
            encoding="utf-8",
        ).stdout.strip()

    def commit(self, subject: str, content: str) -> str:
        (self.path / "file.txt").write_bytes(content.encode())
        self.git("add", "file.txt")
        self.git("commit", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def node(self, subject: str, *parents: str) -> str:
        """Make a commit sharing HEAD's tree with the supplied parent edges."""
        args = ["commit-tree", "HEAD^{tree}", "-m", subject]
        for parent in parents:
            args.extend(["-p", parent])
        return self.git(*args)

    def shallow_clone(self, depth: int) -> Path:
        dest = self.path.parent / "shallow clone"
        self.git(
            "clone",
            "--no-single-branch",
            "--depth",
            str(depth),
            self.path.as_uri(),
            str(dest),
        )
        return dest


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GitRepo:
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    home = tmp_path / "home"
    home.mkdir()
    for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "ReleaseDiff")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.invalid")
        monkeypatch.setenv(f"GIT_{role}_DATE", "2024-01-01T12:00:00+00:00")
    path = tmp_path / "component checkout"
    path.mkdir()
    result = GitRepo(path)
    result.git("init", "--template=", "--object-format=sha1", "-b", "main")
    return result


@pytest.fixture
def partial_ancestry(repo: GitRepo) -> tuple[Path, Path, str, str, str]:
    """Return full and shallow roots, A, B and the surviving common ancestor."""
    common = repo.commit("common", "base\n")
    a = repo.node("A", common)
    long_path = a
    for label in ("one", "two", "three"):
        long_path = repo.node(label, long_path)
    short_path = repo.node("short", common)
    b = repo.node("B", short_path, long_path)
    repo.git("branch", "tip-a", a)
    repo.git("update-ref", "refs/heads/main", b)
    return repo.path, repo.shallow_clone(3), a, b, common


def _write_release_manifest(path: Path, kind: str, **components: str) -> None:
    data = {
        "schema_version": 1,
        "release_id": path.stem,
        "manifest_type": kind,
        "created_at": "2026-12-08T10:00:00Z",
        "components": [{"name": name, "sha": sha} for name, sha in components.items()],
    }
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")


@pytest.fixture
def releases(repo: GitRepo, tmp_path: Path):
    paths = tmp_path / "repos"
    paths.mkdir()
    a0 = repo.commit("A0 base", "api")
    a1 = repo.commit("A1 ativa o novo fluxo de login", "api v2")
    # Only the API checkout requires an override.
    repo.git("clone", str(repo.path), str(tmp_path / "srv api"))
    for name in ("admin", "frontend"):
        repo.git("init", "--template=", "-b", "main", str(paths / name))
    admin = type(repo)(paths / "admin")
    b0 = admin.commit("B0 base", "admin")
    b1 = admin.commit("B1 corrige a validação", "admin 1")
    b2 = admin.commit("B2 ajusta `perfil` | edição", "admin 2")
    c0 = type(repo)(paths / "frontend").commit("C0 base", "frontend")
    for version, kind, api, adm in (
        ("v1", "build", a0, b0),
        ("v2", "deploy", a1, b0),
        ("v3", "deploy", a0, b2),
    ):
        _write_release_manifest(
            tmp_path / f"{version}.json", kind, api=api, admin=adm, frontend=c0
        )
    return tmp_path, (a1, b1, b2)
