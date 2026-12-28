"""Compare validated release manifests against local checkout evidence."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import git_ops as git
from .manifest import ReleaseManifest

DEFAULT_MIGRATION_DIRS: tuple[str, ...] = (
    "migrations",
    "database/migrations",
    "alembic/versions",
    "db/migrate",
)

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
MigrationState = Literal["COMPLETE", "INCOMPLETE", "NOT_APPLICABLE"]
PolicyRule = Literal["rollback", "diverged", "migration"]
VALID_POLICY_RULES: tuple[PolicyRule, ...] = ("rollback", "diverged", "migration")


@dataclass(frozen=True)
class PolicyViolation:
    rule: PolicyRule
    components: tuple[str, ...]


@dataclass(frozen=True)
class MigrationFinding:
    sha: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class MigrationRisk:
    state: MigrationState
    findings: tuple[MigrationFinding, ...] = ()
    error: str | None = None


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
    migration_risk: MigrationRisk = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.migration_risk is None:
            if self.state == "INDETERMINATE":
                default_state: MigrationState = "INCOMPLETE"
            elif self.state in ("ROLLBACK", "DIVERGED"):
                default_state = "COMPLETE"
            else:
                default_state = "NOT_APPLICABLE"
            object.__setattr__(self, "migration_risk", MigrationRisk(default_state))


@dataclass(frozen=True)
class ComparisonResult:
    base_release_id: str
    base_manifest_type: str
    target_release_id: str
    target_manifest_type: str
    verdict: Verdict
    evidence_complete: bool
    components: tuple[ComponentResult, ...]


def normalize_migration_dir(value: str | Path) -> str:
    """Normalize a repository-relative migration directory without touching host disk."""
    if isinstance(value, Path):
        if value.is_absolute() or value.drive or str(value).startswith(("/", "\\")):
            raise ValueError(
                f"migration directory must be relative to repository root: {value!r}"
            )
        raw = value.as_posix()
    elif isinstance(value, str):
        raw = value
    else:
        raise TypeError("migration directory must be a str or Path")
    if not raw or not raw.strip():
        raise ValueError("migration directory must be a non-empty relative path")
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[/\\]", raw) or re.fullmatch(r"[A-Za-z]:", raw):
        raise ValueError(
            f"migration directory must be relative to repository root: {raw!r}"
        )
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"migration directory cannot contain '..': {raw!r}")
        parts.append(part)
    if not parts:
        raise ValueError(f"migration directory must name a subdirectory: {raw!r}")
    return "/".join(parts)


def _resolve_migration_dirs(
    migration_dirs: Sequence[str | Path] | None,
) -> tuple[str, ...]:
    if migration_dirs is None:
        return DEFAULT_MIGRATION_DIRS
    if isinstance(migration_dirs, (str, Path)):
        raise TypeError(
            "migration_dirs must be a sequence of paths, not a single path"
        )
    return tuple(dict.fromkeys(normalize_migration_dir(d) for d in migration_dirs))


def _matches_migration_dir(path: str, dirs: tuple[str, ...]) -> bool:
    return any(path.startswith(f"{prefix}/") for prefix in dirs)


def _inspect_migrations(
    repo: Path, exited: tuple[git.Commit, ...], dirs: tuple[str, ...]
) -> MigrationRisk:
    if not exited:
        return MigrationRisk("COMPLETE")
    paths_by_sha, errors_by_sha = git.commits_changed_paths(
        repo, tuple(commit.sha for commit in exited)
    )
    findings: list[MigrationFinding] = []
    errors: list[str] = []
    for commit in exited:
        if commit.sha in errors_by_sha:
            errors.append(f"{commit.sha[:12]}: {errors_by_sha[commit.sha]}")
            continue
        changed = paths_by_sha.get(commit.sha, ())
        matched = tuple(sorted({p for p in changed if _matches_migration_dir(p, dirs)}))
        if matched:
            findings.append(MigrationFinding(commit.sha, matched))
    if errors:
        return MigrationRisk("INCOMPLETE", tuple(findings), "; ".join(errors))
    return MigrationRisk("COMPLETE", tuple(findings))


def _component(
    name: str,
    base: str | None,
    target: str | None,
    checkout: str | Path | None,
    dirs: tuple[str, ...],
) -> ComponentResult:
    if base is None:
        return ComponentResult(
            name, base, target, "ADDED", migration_risk=MigrationRisk("NOT_APPLICABLE")
        )
    if target is None:
        return ComponentResult(
            name,
            base,
            target,
            "REMOVED",
            migration_risk=MigrationRisk("NOT_APPLICABLE"),
        )
    if base == target:
        return ComponentResult(
            name,
            base,
            target,
            "UNCHANGED",
            migration_risk=MigrationRisk("NOT_APPLICABLE"),
        )

    try:
        if checkout is None or not git.is_checkout_root(Path(checkout)):
            return ComponentResult(
                name,
                base,
                target,
                "INDETERMINATE",
                "REPO_UNAVAILABLE",
                migration_risk=MigrationRisk("INCOMPLETE"),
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
                migration_risk=MigrationRisk("INCOMPLETE"),
            )
        if shallow and not git.history_complete(repo, base, target):
            return ComponentResult(
                name,
                base,
                target,
                "INDETERMINATE",
                "SHALLOW_INCOMPLETE_HISTORY",
                migration_risk=MigrationRisk("INCOMPLETE"),
            )

        bases = git.merge_bases(repo, base, target)
        if not bases:
            return ComponentResult(
                name,
                base,
                target,
                "INDETERMINATE",
                "UNRELATED_HISTORIES",
                migration_risk=MigrationRisk("INCOMPLETE"),
            )
        state: State
        if bases == (base,):
            state = "FORWARD"
        elif bases == (target,):
            state = "ROLLBACK"
        else:
            state = "DIVERGED"
        entered = git.exclusive_commits(repo, base, target) if state != "ROLLBACK" else ()
        exited = git.exclusive_commits(repo, target, base) if state != "FORWARD" else ()
        stat = git.diff_stat(repo, base, target)
    except git.GitError as exc:
        return ComponentResult(
            name,
            base,
            target,
            "INDETERMINATE",
            "GIT_ERROR",
            error=str(exc),
            migration_risk=MigrationRisk("INCOMPLETE"),
        )

    risk = (
        _inspect_migrations(repo, exited, dirs)
        if state in ("ROLLBACK", "DIVERGED")
        else MigrationRisk("NOT_APPLICABLE")
    )
    return ComponentResult(
        name,
        base,
        target,
        state,
        merge_bases=bases,
        entered=entered,
        exited=exited,
        diff_stat=stat,
        migration_risk=risk,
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
    base: ReleaseManifest,
    target: ReleaseManifest,
    checkouts: Mapping[str, str | Path],
    migration_dirs: Sequence[str | Path] | None = None,
) -> ComparisonResult:
    """Compare by component name in lexical order; isolate each Git failure."""
    dirs = _resolve_migration_dirs(migration_dirs)
    before = {c.name: c.sha for c in base.components}
    after = {c.name: c.sha for c in target.components}
    components = tuple(
        _component(name, before.get(name), after.get(name), checkouts.get(name), dirs)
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


def evaluate_policy_gates(
    result: ComparisonResult, fail_on: Sequence[str] | None
) -> tuple[PolicyViolation, ...]:
    """Evaluate repeatable CI/CD policy gates against a ComparisonResult."""
    if not fail_on:
        return ()
    if isinstance(fail_on, str):
        raise TypeError("fail_on must be a sequence of policy rules, not a single string")

    rules: list[PolicyRule] = []
    for raw in fail_on:
        if raw not in VALID_POLICY_RULES:
            raise ValueError(f"unknown policy rule: {raw!r}")
        if raw not in rules:
            rules.append(raw)  # type: ignore[arg-type]

    violations: list[PolicyViolation] = []
    for rule in rules:
        if rule == "rollback":
            matched = tuple(c.name for c in result.components if c.state == "ROLLBACK")
            if matched or result.verdict in ("CLEAN_ROLLBACK", "MIXED_ROLLBACK"):
                violations.append(PolicyViolation("rollback", matched))
        elif rule == "diverged":
            matched = tuple(c.name for c in result.components if c.state == "DIVERGED")
            if matched or result.verdict == "DIVERGED":
                violations.append(PolicyViolation("diverged", matched))
        elif rule == "migration":
            matched = tuple(c.name for c in result.components if c.migration_risk.findings)
            if matched:
                violations.append(PolicyViolation("migration", matched))
    return tuple(violations)
