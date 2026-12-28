"""Generate validated Manifest v1 snapshots from local Git checkouts."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from . import git_ops as git
from .manifest import (
    COMPONENT_NAME_RE,
    ComponentSpec,
    ReleaseManifest,
    manifest_to_dict,
    parse_manifest,
)


class SnapshotError(ValueError):
    """Snapshot discovery or Git inspection failed."""


def default_created_at() -> str:
    """Return the current UTC timestamp in ISO 8601 format ending with 'Z'."""
    return (
        datetime.now(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def discover_checkouts(
    repos_dir: Path | None,
    overrides: Mapping[str, str | Path] | Sequence[tuple[str, str | Path]] = (),
    *,
    default_repos_dir: Path = Path("repos"),
) -> dict[str, Path]:
    """Scan local Git checkouts in repos_dir and merge explicit --repo overrides."""
    override_items = (
        list(overrides.items()) if isinstance(overrides, Mapping) else list(overrides)
    )
    checkouts: dict[str, Path] = {}

    scan_dir: Path | None
    if repos_dir is not None:
        if not repos_dir.is_dir():
            raise SnapshotError(f"diretório de repositórios indisponível: {repos_dir}")
        scan_dir = repos_dir
    elif default_repos_dir.is_dir():
        scan_dir = default_repos_dir
    elif not override_items:
        raise SnapshotError(
            f"diretório de repositórios não encontrado: {default_repos_dir}"
        )
    else:
        scan_dir = None

    if scan_dir is not None:
        try:
            entries = sorted(scan_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise SnapshotError(
                f"falha ao listar diretório de repositórios {scan_dir}: {exc}"
            ) from exc
        for entry in entries:
            if entry.is_dir() and (entry / ".git").exists():
                checkouts[entry.name] = entry

    for name, path in override_items:
        checkouts[name] = Path(path)

    if not checkouts:
        raise SnapshotError("nenhum repositório Git encontrado para gerar o snapshot")

    return dict(sorted(checkouts.items()))


def create_snapshot(
    release_id: str,
    checkouts: Mapping[str, str | Path],
    *,
    manifest_type: str = "deploy",
    created_at: str | None = None,
    with_remote: bool = False,
) -> ReleaseManifest:
    """Build and schema-validate a Manifest v1 snapshot from local Git checkouts."""
    if not isinstance(release_id, str) or not release_id.strip():
        raise SnapshotError("release_id deve ser uma string não vazia")
    if not checkouts:
        raise SnapshotError("nenhum componente fornecido para gerar o snapshot")

    specs: list[ComponentSpec] = []
    for name in sorted(checkouts):
        if not isinstance(name, str) or not COMPONENT_NAME_RE.fullmatch(name):
            raise SnapshotError(f"nome de componente inválido: {name!r}")
        repo = Path(checkouts[name])
        if not repo.is_dir():
            raise SnapshotError(
                f"componente {name!r}: checkout indisponível ou não é diretório ({repo})"
            )
        try:
            if not git.is_checkout_root(repo):
                raise SnapshotError(
                    f"componente {name!r}: diretório não é um checkout Git válido ({repo})"
                )
            sha = git.head_commit(repo)
            repository: str | None = None
            if with_remote:
                raw_url = git.origin_remote_url(repo)
                if raw_url is not None:
                    repository = git.normalize_remote_repository(raw_url)
        except git.GitError as exc:
            raise SnapshotError(f"componente {name!r}: falha ao consultar Git ({exc})") from exc
        specs.append(ComponentSpec(name, sha, repository))

    stamp = default_created_at() if created_at is None else created_at
    candidate = ReleaseManifest(
        schema_version=1,
        release_id=release_id,
        manifest_type=manifest_type,
        created_at=stamp,
        components=tuple(specs),
    )
    return parse_manifest(manifest_to_dict(candidate), source="<snapshot>")
