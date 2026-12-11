"""Compare validated release manifests against local checkout evidence."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import git_ops as git
from .manifest import ReleaseManifest

State = Literal[
    "ADDED", "REMOVED", "UNCHANGED", "FORWARD", "ROLLBACK", "DIVERGED", "INDETERMINATE"
]
Reason = Literal[
    "REPO_UNAVAILABLE",
    "COMMIT_NOT_FOUND",
    "SHALLOW_MISSING_COMMIT",
    "SHALLOW_INCOMPLETE_HISTORY",
    "UNRELATED_HISTORIES",
    "GIT_ERROR",
]
Verdict = Literal[
    "IDENTICAL",
    "FORWARD",
    "CLEAN_ROLLBACK",
    "MIXED_ROLLBACK",
    "DIVERGED",
    "INDETERMINATE",
]


@dataclass(frozen=True)
class ComponentResult:
    name: str
    base_sha: str | None
    target_sha: str | None
    state: State
    reason: Reason | None = None
    missing_shas: tuple[str, ...] = ()
    error: str | None = None
    entered: tuple[git.Commit, ...] = ()
    exited: tuple[git.Commit, ...] = ()
    merge_bases: tuple[str, ...] = ()
    diff_stat: str | None = None


@dataclass(frozen=True)
class ComparisonResult:
    base_release_id: str
    base_manifest_type: str
    target_release_id: str
    target_manifest_type: str
    verdict: Verdict
    evidence_complete: bool
    components: tuple[ComponentResult, ...]


def _component(
    name: str, base: str | None, target: str | None, checkout: str | Path | None
) -> ComponentResult:
    if base is None:
        return ComponentResult(name, base, target, "ADDED")
    if target is None:
        return ComponentResult(name, base, target, "REMOVED")
    if base == target:
        return ComponentResult(name, base, target, "UNCHANGED")

    try:
        if checkout is None or not git.is_checkout_root(Path(checkout)):
            return ComponentResult(
                name, base, target, "INDETERMINATE", "REPO_UNAVAILABLE"
            )
        repo = Path(checkout)
        shallow = git.is_shallow(repo)
        missing = tuple(sha for sha in (base, target) if not git.has_commit(repo, sha))
        if missing:
            return ComponentResult(
                name,
                base,
                target,
                "INDETERMINATE",
                "SHALLOW_MISSING_COMMIT" if shallow else "COMMIT_NOT_FOUND",
                missing,
            )
        if shallow and not git.history_complete(repo, base, target):
            return ComponentResult(
                name, base, target, "INDETERMINATE", "SHALLOW_INCOMPLETE_HISTORY"
            )

        bases = git.merge_bases(repo, base, target)
        if not bases:
            return ComponentResult(
                name, base, target, "INDETERMINATE", "UNRELATED_HISTORIES"
            )
        state: State
        if bases == (base,):
            state = "FORWARD"
        elif bases == (target,):
            state = "ROLLBACK"
        else:
            state = "DIVERGED"
        return ComponentResult(
            name,
            base,
            target,
            state,
            merge_bases=bases,
            entered=git.exclusive_commits(repo, base, target)
            if state != "ROLLBACK"
            else (),
            exited=git.exclusive_commits(repo, target, base)
            if state != "FORWARD"
            else (),
            diff_stat=git.diff_stat(repo, base, target),
        )
    except git.GitError as exc:
        return ComponentResult(
            name, base, target, "INDETERMINATE", "GIT_ERROR", error=str(exc)
        )


def _verdict(states: set[State]) -> Verdict:
    if "INDETERMINATE" in states:
        return "INDETERMINATE"
    if states == {"UNCHANGED"}:
        return "IDENTICAL"
    if "ROLLBACK" in states:
        return (
            "CLEAN_ROLLBACK"
            if states <= {"ROLLBACK", "UNCHANGED"}
            else "MIXED_ROLLBACK"
        )
    if "DIVERGED" in states:
        return "DIVERGED"
    return "FORWARD"


def compare_manifests(
    base: ReleaseManifest, target: ReleaseManifest, checkouts: Mapping[str, str | Path]
) -> ComparisonResult:
    """Compare by component name in lexical order; isolate each Git failure."""
    before = {c.name: c.sha for c in base.components}
    after = {c.name: c.sha for c in target.components}
    components = tuple(
        _component(name, before.get(name), after.get(name), checkouts.get(name))
        for name in sorted(before.keys() | after.keys())
    )
    verdict = _verdict({c.state for c in components})
    return ComparisonResult(
        base.release_id,
        base.manifest_type,
        target.release_id,
        target.manifest_type,
        verdict,
        verdict != "INDETERMINATE",
        components,
    )
