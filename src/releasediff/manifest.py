"""Read and validate version 1 release manifests."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

COMPONENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    sha: str
    repository: str | None = None


@dataclass(frozen=True)
class ReleaseManifest:
    schema_version: int
    release_id: str
    manifest_type: str
    created_at: str
    components: tuple[ComponentSpec, ...]


class ManifestError(ValueError):
    """Invalid or unreadable manifest."""


def _fields(value, required, optional, location):
    if not isinstance(value, dict):
        raise ManifestError(f"{location}: expected an object")
    for key in required:
        if key not in value:
            raise ManifestError(f"{location}.{key}: missing field")
    for key in value:
        if key not in required and key not in optional:
            raise ManifestError(f"{location}.{key}: unknown field")


def _text(value, location):
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{location}: expected a non-empty string")
    return value


def parse_manifest(data, source: str | Path = "<memory>") -> ReleaseManifest:
    """Validate a decoded JSON object, retaining its original timestamp."""
    _fields(
        data,
        ("schema_version", "release_id", "manifest_type", "created_at", "components"),
        (),
        source,
    )
    version = data["schema_version"]
    if type(version) is not int or version != 1:
        raise ManifestError(f"{source}.schema_version: expected integer 1")
    release_id = _text(data["release_id"], f"{source}.release_id")
    kind = data["manifest_type"]
    if kind not in ("build", "deploy"):
        raise ManifestError(f"{source}.manifest_type: expected build or deploy")
    stamp = _text(data["created_at"], f"{source}.created_at")
    try:
        if not re.search(r"[Tt ](?:[01][0-9]|2[0-3])", stamp) or not re.search(
            r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)$", stamp
        ):
            raise ValueError
        parsed = datetime.fromisoformat(stamp)
        if parsed.utcoffset() is None:
            raise ValueError
    except ValueError as exc:
        raise ManifestError(
            f"{source}.created_at: expected ISO 8601 date and time with timezone"
        ) from exc

    entries = data["components"]
    mapped = isinstance(entries, dict)
    if not isinstance(entries, (list, dict)) or not entries:
        raise ManifestError(f"{source}.components: expected a non-empty object or array")
    components = []
    names = set()
    sha_field = "commit" if mapped else "sha"
    items = entries.items() if mapped else enumerate(entries)
    for key, entry in items:
        loc = f"{source}.components[{key}]"
        required = ("commit",) if mapped else ("name", "sha")
        _fields(entry, required, ("repository",), loc)
        name = _text(key if mapped else entry["name"], f"{loc}.name")
        if not COMPONENT_NAME_RE.fullmatch(name):
            raise ManifestError(f"{loc}.name: invalid component name")
        if name in names:
            raise ManifestError(f"{loc}.name: duplicate component {name!r}")
        names.add(name)
        sha = entry[sha_field]
        if not isinstance(sha, str) or not re.fullmatch(r"[A-Fa-f0-9]{40}", sha):
            raise ManifestError(f"{loc}.{sha_field}: expected 40 hexadecimal characters")
        repository = entry.get("repository")
        if repository is not None:
            _text(repository, f"{loc}.repository")
        components.append(ComponentSpec(name, sha.lower(), repository))
    return ReleaseManifest(version, release_id, kind, stamp, tuple(components))


def load_manifest(path: str | Path) -> ReleaseManifest:
    """Read UTF-8 JSON and reject repeated keys before they are overwritten."""
    path = Path(path)

    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ManifestError(f"{path}: duplicate JSON key {key!r}")
            obj[key] = value
        return obj

    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    return parse_manifest(data, path)


def manifest_to_dict(manifest: ReleaseManifest) -> dict[str, object]:
    """Serialize a ReleaseManifest into canonical Manifest v1 primary object form."""
    components: dict[str, dict[str, str]] = {}
    for comp in sorted(manifest.components, key=lambda c: c.name):
        entry: dict[str, str] = {"commit": comp.sha}
        if comp.repository is not None:
            entry["repository"] = comp.repository
        components[comp.name] = entry
    return {
        "schema_version": manifest.schema_version,
        "release_id": manifest.release_id,
        "manifest_type": manifest.manifest_type,
        "created_at": manifest.created_at,
        "components": components,
    }


def dump_manifest(manifest: ReleaseManifest) -> str:
    """Format a ReleaseManifest as deterministic indented JSON."""
    return json.dumps(manifest_to_dict(manifest), indent=2, ensure_ascii=False)
