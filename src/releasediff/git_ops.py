"""Local read-only queries. Ancestry always describes the visible commit graph."""

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitError(RuntimeError):
    """Git could not complete a query."""


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str


def _sha(value: str) -> str:
    if not re.fullmatch("[0-9a-fA-F]{40}", value):
        raise ValueError(f"Expected a full SHA-1, got {value!r}")
    return value.lower()


def _git_env() -> dict[str, str]:
    # Never discover a parent repository, inherit a caller's object store, or fetch missing objects.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        LC_ALL="C",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ATTR_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    return env


def _git_bytes(
    repo: Path,
    *args: str,
    input_bytes: bytes = b"",
    allowed: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[bytes]:
    command = ["git", "--git-dir=.git", *args]
    try:
        result = subprocess.run(
            command,
            cwd=repo,
            env=_git_env(),
            input=input_bytes,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitError(f"{repo}: {args[0]}: {exc}") from exc
    if result.returncode not in allowed:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"{repo}: {args[0]} exited {result.returncode}: {err}")
    return result


def _git(
    repo: Path, *args: str, input_text: str = "", allowed: tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess[str]:
    # Pin the gitdir (also accepts worktree gitfiles).
    command = ["git", "--git-dir=.git", *args]
    try:
        result = subprocess.run(
            command,
            cwd=repo,
            env=_git_env(),
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
    except OSError as exc:
        raise GitError(f"{repo}: {args[0]}: {exc}") from exc
    if result.returncode not in allowed:
        raise GitError(
            f"{repo}: {args[0]} exited {result.returncode}: {result.stderr.strip()}"
        )
    return result


def is_checkout_root(repo: Path) -> bool:
    """Accept a worktree root, including a linked worktree."""
    if not (repo / ".git").exists():
        return False
    result = _git(repo, "rev-parse", "--show-toplevel", allowed=(0, 128))
    if result.returncode:
        if (
            "not a git repository" in result.stderr
            or "must be run in a work tree" in result.stderr
        ):
            return False
        raise GitError(f"{repo}: {result.stderr.strip()}")
    return Path(result.stdout.rstrip("\n")).resolve() == repo.resolve()


def is_shallow(repo: Path) -> bool:
    return _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"


def has_commit(repo: Path, sha: str) -> bool:
    """Check the exact object type, without peeling annotated tags."""
    sha = _sha(sha)
    result = _git(
        repo, "cat-file", "--batch-check=%(objecttype)", input_text=sha + "\n"
    )
    if result.stderr:
        raise GitError(f"{repo}: cat-file: {result.stderr.strip()}")
    return result.stdout.rstrip("\n") == "commit"


def is_ancestor(repo: Path, base: str, target: str) -> bool:
    """A negative in a shallow graph can reflect missing history."""
    return (
        _git(
            repo,
            "merge-base",
            "--is-ancestor",
            _sha(base),
            _sha(target),
            allowed=(0, 1),
        ).returncode
        == 0
    )


def merge_bases(repo: Path, base: str, target: str) -> tuple[str, ...]:
    """All best common ancestors visible locally, sorted by SHA."""
    result = _git(repo, "merge-base", "--all", _sha(base), _sha(target), allowed=(0, 1))
    return tuple(sorted(result.stdout.splitlines()))


def exclusive_commits(repo: Path, base: str, target: str) -> tuple[Commit, ...]:
    """Target minus base in reverse topological order (parents before children)."""
    output = _git(
        repo,
        "log",
        "--topo-order",
        "--reverse",
        "--no-notes",
        "--no-show-signature",
        "--encoding=UTF-8",
        "-z",
        "--format=%H%x00%s",
        f"{_sha(base)}..{_sha(target)}",
        "--",
    ).stdout
    fields = output.removesuffix("\0").split("\0") if output else []
    return tuple(
        Commit(sha, subject)
        for sha, subject in zip(fields[::2], fields[1::2], strict=True)
    )


def diff_stat(repo: Path, base: str, target: str) -> str:
    """English shortstat from base tree to target tree; empty string means identical trees."""
    return _git(
        repo,
        "diff",
        "--shortstat",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--ignore-submodules=none",
        _sha(base),
        _sha(target),
        "--",
    ).stdout.strip()


def commit_changed_paths(repo: Path, sha: str) -> tuple[str, ...]:
    """Paths touched by sha relative to its true first parent (or empty tree for a real root).

    Reads path output as raw bytes, splits by NUL before reversible surrogateescape
    decoding so CR, LF, CRLF, backslashes, and arbitrary non-UTF-8 bytes remain intact.
    """
    sha = _sha(sha)
    if not has_commit(repo, sha):
        raise GitError(f"{repo}: commit not found: {sha}")
    parents: list[str] = []
    for line in _git(repo, "cat-file", "commit", sha).stdout.splitlines():
        if not line:
            break
        if line.startswith("parent "):
            parents.append(_sha(line[7:].strip()))
    if not parents:
        reference = EMPTY_TREE_SHA
    else:
        reference = parents[0]
        if not has_commit(repo, reference):
            raise GitError(f"{repo}: missing first parent {reference} for {sha}")
    raw = _git_bytes(
        repo,
        "diff-tree",
        "-r",
        "--no-commit-id",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        "--name-only",
        "-z",
        reference,
        sha,
        "--",
    ).stdout
    raw_paths = raw.removesuffix(b"\x00").split(b"\x00") if raw else []
    decoded = (item.decode("utf-8", errors="surrogateescape") for item in raw_paths)
    return tuple(dict.fromkeys(decoded))


def history_complete(repo: Path, base: str, target: str) -> bool:
    """Prove exclusive commits and best common ancestors in a shallow checkout."""
    base, target = _sha(base), _sha(target)
    filename = _git(repo, "rev-parse", "--git-path", "shallow").stdout.rstrip("\n")
    try:
        boundaries = (repo / filename).read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as exc:
        raise GitError(f"{repo}: shallow boundaries: {exc}") from exc
    needed = set(
        _git(repo, "rev-list", f"{base}...{target}", "--").stdout.splitlines()
    )
    bases = merge_bases(repo, base, target)
    if len(bases) > 1:
        needed.update(bases)
    for boundary in boundaries:
        if not re.fullmatch("[0-9a-f]{40}", boundary):
            raise GitError(f"{repo}: invalid shallow boundary")
        left = is_ancestor(repo, boundary, base)
        right = is_ancestor(repo, boundary, target)
        if left != right:
            return False
        if left:
            descendants = _git(
                repo, "rev-list", "--ancestry-path", f"{boundary}..{base}", target, "--"
            ).stdout.splitlines()
            if not needed.issubset(descendants):
                return False
    return True
