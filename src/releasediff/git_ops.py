"""Local read-only queries. Ancestry always describes the visible commit graph."""

import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
COMMIT_BATCH_SIZE = 256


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


def _redact_repo(repo: Path, text: str) -> str:
    """Strip local absolute or relative checkout paths from shareable diagnostics."""
    candidates = {str(repo), repo.as_posix()}
    try:
        resolved = repo.resolve()
        candidates.update({str(resolved), resolved.as_posix()})
    except OSError:
        pass
    flags = re.IGNORECASE if os.name == "nt" else 0
    redacted = text
    for candidate in sorted(
        (c for c in candidates if c and c != "."), key=len, reverse=True
    ):
        redacted = re.sub(re.escape(candidate), "<checkout>", redacted, flags=flags)
    return redacted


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
        raise GitError(_redact_repo(repo, f"{args[0]}: {exc}")) from exc
    if result.returncode not in allowed:
        err = _redact_repo(
            repo, result.stderr.decode("utf-8", errors="replace").strip()
        )
        raise GitError(f"{args[0]} exited {result.returncode}: {err}")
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
        raise GitError(_redact_repo(repo, f"{args[0]}: {exc}")) from exc
    if result.returncode not in allowed:
        err = _redact_repo(repo, result.stderr.strip())
        raise GitError(f"{args[0]} exited {result.returncode}: {err}")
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
        raise GitError(_redact_repo(repo, result.stderr.strip()))
    return Path(result.stdout.rstrip("\n")).resolve() == repo.resolve()


def is_shallow(repo: Path) -> bool:
    return _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"


def head_commit(repo: Path) -> str:
    """Resolve HEAD to its full lowercase 40-character SHA-1 commit ID."""
    raw = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    try:
        return _sha(raw)
    except ValueError as exc:
        raise GitError(f"HEAD commit is not a 40-character SHA-1: {raw!r}") from exc


def origin_remote_url(repo: Path) -> str | None:
    """Return the configured 'origin' remote URL, or None when absent."""
    result = _git(repo, "remote", "get-url", "origin", allowed=(0, 2, 128))
    if result.returncode == 0:
        url = result.stdout.strip()
        return url or None
    if "no such remote" in result.stderr.lower():
        return None
    err = _redact_repo(repo, result.stderr.strip())
    raise GitError(f"remote exited {result.returncode}: {err}")


def normalize_remote_repository(url: str) -> str | None:
    """Normalize a Git remote URL into 'owner/repo' (or multi-segment slug) metadata.

    Local filesystem paths and file:// URLs return None to avoid leaking host paths.
    """
    raw = url.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return None

    path: str | None = None
    if "://" in raw:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in ("http", "https", "ssh", "git"):
            return None
        if not parsed.hostname:
            return None
        path = parsed.path
    elif "\\" not in raw and not re.match(r"^[A-Za-z]:", raw):
        match = re.fullmatch(r"(?:([^@\s/:]+)@)?([A-Za-z0-9._-]+):(.+)", raw)
        if match and (match.group(1) is not None or "." in match.group(2)):
            path = match.group(3)

    if path is None:
        return None

    cleaned = path.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4].rstrip("/")
    segments = [seg for seg in cleaned.split("/") if seg]
    if len(segments) < 2 or any(seg in (".", "..") for seg in segments):
        return None
    return "/".join(segments)


def has_commit(repo: Path, sha: str) -> bool:
    """Check the exact object type, without peeling annotated tags."""
    sha = _sha(sha)
    result = _git(
        repo, "cat-file", "--batch-check=%(objecttype)", input_text=sha + "\n"
    )
    if result.stderr:
        raise GitError(f"cat-file: {_redact_repo(repo, result.stderr.strip())}")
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


def _parse_batch_commits(
    repo: Path, chunk_shas: list[str]
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Read raw commit headers in one cat-file --batch call without applying shallow grafts."""
    first_parent: dict[str, str | None] = {}
    errors: dict[str, str] = {}
    stdin_data = ("\n".join(chunk_shas) + "\n").encode("ascii")
    try:
        proc = _git_bytes(repo, "cat-file", "--batch", input_bytes=stdin_data)
    except GitError as exc:
        for sha in chunk_shas:
            errors[sha] = str(exc)
        return {}, errors

    raw = proc.stdout
    pos = 0
    total = len(raw)
    for queried in chunk_shas:
        nl = raw.find(b"\n", pos)
        if nl == -1:
            errors[queried] = "truncated cat-file --batch stream"
            continue
        header = raw[pos:nl].decode("ascii", errors="replace")
        pos = nl + 1
        if header.endswith(" missing"):
            errors[queried] = f"commit not found: {queried}"
            continue
        parts = header.split(" ")
        if len(parts) != 3:
            errors[queried] = f"unexpected cat-file header for {queried}"
            continue
        _, obj_type, size_text = parts
        size = int(size_text)
        if pos + size > total:
            errors[queried] = f"truncated object body for {queried}"
            pos = total
            continue
        body = raw[pos : pos + size]
        pos += size + (1 if pos + size < total and raw[pos + size] == 0x0A else 0)
        if obj_type != "commit":
            errors[queried] = f"expected commit object, got {obj_type}: {queried}"
            continue
        parents: list[str] = []
        for raw_line in body.split(b"\n"):
            if not raw_line:
                break
            if raw_line.startswith(b"parent "):
                parents.append(_sha(raw_line[7:].strip().decode("ascii")))
        first_parent[queried] = parents[0] if parents else None

    if not first_parent:
        return {}, errors

    # Verify any external first_parent not already proven to be a commit in this batch.
    external = list(
        dict.fromkeys(
            fp
            for fp in first_parent.values()
            if fp is not None and fp not in first_parent
        )
    )
    valid_external: set[str] = set()
    if external:
        try:
            chk = _git_bytes(
                repo,
                "cat-file",
                "--batch-check=%(objectname) %(objecttype)",
                input_bytes=("\n".join(external) + "\n").encode("ascii"),
            )
            for line in chk.stdout.decode("ascii", errors="replace").splitlines():
                tokens = line.split(" ")
                if len(tokens) == 2 and tokens[1] == "commit":
                    valid_external.add(tokens[0])
        except GitError as exc:
            for sha, fp in list(first_parent.items()):
                if fp in external:
                    errors[sha] = str(exc)
                    del first_parent[sha]
            return first_parent, errors

    for sha, fp in list(first_parent.items()):
        if fp is not None and fp not in first_parent and fp not in valid_external:
            errors[sha] = f"missing first parent {fp} for {sha}"
            del first_parent[sha]

    return first_parent, errors


def _parse_diff_tree_stream(
    raw_stdout: bytes, expected_shas: set[str]
) -> dict[str, tuple[str, ...]] | None:
    """Parse raw NUL-delimited diff-tree --stdin output unambiguously.

    Every file record starts with ':' metadata followed unconditionally by its raw path
    token, so SHA-like paths, ':'-prefixed paths, control characters, and empty commits
    (emitted via --always) associate unambiguously with their commit header.
    """
    tokens = raw_stdout.removesuffix(b"\x00").split(b"\x00") if raw_stdout else []
    grouped: dict[str, list[str]] = {}
    current: str | None = None
    idx = 0
    total = len(tokens)
    while idx < total:
        tok = tokens[idx]
        if not tok.startswith(b":"):
            text = tok.decode("ascii", errors="replace").strip()
            if not re.fullmatch("[0-9a-fA-F]{40}", text):
                return None
            current = text.lower()
            grouped.setdefault(current, [])
            idx += 1
        else:
            if current is None or idx + 1 >= total:
                return None
            path_str = tokens[idx + 1].decode("utf-8", errors="surrogateescape")
            grouped[current].append(path_str)
            idx += 2
    if set(grouped.keys()) != expected_shas:
        return None
    return {sha: tuple(dict.fromkeys(paths)) for sha, paths in grouped.items()}


def _diff_tree_pairs(
    repo: Path,
    pairs: list[tuple[str, str | None]],
    paths_out: dict[str, tuple[str, ...]],
    errors_out: dict[str, str],
) -> None:
    if not pairs:
        return
    stdin_lines = [
        f"{sha}\n" if fp is None else f"{sha} {fp}\n" for sha, fp in pairs
    ]
    try:
        proc = subprocess.run(
            [
                "git",
                "--git-dir=.git",
                "diff-tree",
                "--stdin",
                "--always",
                "--root",
                "--first-parent",
                "-m",
                "-r",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                "-z",
            ],
            cwd=repo,
            env=_git_env(),
            input="".join(stdin_lines).encode("ascii"),
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        msg = _redact_repo(repo, f"diff-tree: {exc}")
        for sha, _ in pairs:
            errors_out[sha] = msg
        return

    if proc.returncode == 0:
        expected = {sha for sha, _ in pairs}
        parsed = _parse_diff_tree_stream(proc.stdout, expected)
        if parsed is not None:
            paths_out.update(parsed)
            return

    if len(pairs) == 1:
        sha, _ = pairs[0]
        err = _redact_repo(
            repo, proc.stderr.decode("utf-8", errors="replace").strip()
        )
        errors_out[sha] = (
            f"diff-tree exited {proc.returncode}: {err}"
            if proc.returncode
            else "malformed diff-tree output"
        )
        return

    # Bisect failing batch to isolate corrupt/missing intermediate trees while preserving
    # batch execution and proven findings before and after the broken object.
    mid = len(pairs) // 2
    _diff_tree_pairs(repo, pairs[:mid], paths_out, errors_out)
    _diff_tree_pairs(repo, pairs[mid:], paths_out, errors_out)


def commits_changed_paths(
    repo: Path,
    shas: Sequence[str],
    *,
    batch_size: int = COMMIT_BATCH_SIZE,
) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    """Inspect changed paths for shas in bounded stdin batches, isolating per-commit errors."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    normalized = [_sha(s) for s in shas]
    unique = list(dict.fromkeys(normalized))
    if not unique:
        return {}, {}

    paths_by_sha: dict[str, tuple[str, ...]] = {}
    errors_by_sha: dict[str, str] = {}
    for offset in range(0, len(unique), batch_size):
        chunk = unique[offset : offset + batch_size]
        first_parents, chunk_errors = _parse_batch_commits(repo, chunk)
        errors_by_sha.update(chunk_errors)
        pairs = [(sha, first_parents[sha]) for sha in chunk if sha in first_parents]
        _diff_tree_pairs(repo, pairs, paths_by_sha, errors_by_sha)
    return paths_by_sha, errors_by_sha


def commit_changed_paths(repo: Path, sha: str) -> tuple[str, ...]:
    """Paths touched by sha relative to its true first parent (or empty tree for a real root)."""
    target = _sha(sha)
    paths_by_sha, errors_by_sha = commits_changed_paths(repo, (target,))
    if target in errors_by_sha:
        raise GitError(errors_by_sha[target])
    return paths_by_sha[target]


def history_complete(repo: Path, base: str, target: str) -> bool:
    """Prove exclusive commits and best common ancestors in a shallow checkout."""
    base, target = _sha(base), _sha(target)
    filename = _git(repo, "rev-parse", "--git-path", "shallow").stdout.rstrip("\n")
    try:
        boundaries = (repo / filename).read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as exc:
        raise GitError(_redact_repo(repo, f"shallow boundaries: {exc}")) from exc
    needed = set(
        _git(repo, "rev-list", f"{base}...{target}", "--").stdout.splitlines()
    )
    bases = merge_bases(repo, base, target)
    if len(bases) > 1:
        needed.update(bases)
    for boundary in boundaries:
        if not re.fullmatch("[0-9a-f]{40}", boundary):
            raise GitError("invalid shallow boundary")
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
