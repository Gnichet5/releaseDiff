import json
import re
from dataclasses import FrozenInstanceError

import pytest

from releasediff.engine import compare_manifests
from releasediff.manifest import (
    ComponentSpec,
    ManifestError,
    load_manifest,
    parse_manifest,
)
from releasediff.renderers import render_json


@pytest.fixture
def data():
    return {
        "schema_version": 1,
        "release_id": "r1",
        "manifest_type": "build",
        "created_at": "2024-02-29T12:34:56Z",
        "components": [{"name": "app_2.0-x", "sha": "Ab" * 20}],
    }


@pytest.mark.parametrize("kind", ["build", "deploy"])
@pytest.mark.parametrize("stamp", ["2024-02-29T12:34:56Z", "2025-12-31T23:59:59.123-03:30"])
def test_valid(data, kind, stamp, tmp_path):
    data.update(manifest_type=kind, created_at=stamp)
    data["components"].extend(
        [
            {"name": "api", "sha": "0" * 40, "repository": None},
            {"name": "web", "sha": "1" * 40, "repository": "org/web"},
        ]
    )
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = load_manifest(path)
    assert result == parse_manifest(data, path)
    assert (
        result.schema_version,
        result.release_id,
        result.manifest_type,
        result.created_at,
    ) == (1, "r1", kind, stamp)
    assert result.components == (
        ComponentSpec("app_2.0-x", "ab" * 20),
        ComponentSpec("api", "0" * 40),
        ComponentSpec("web", "1" * 40, "org/web"),
    )
    with pytest.raises(FrozenInstanceError):
        result.release_id = "changed"
    with pytest.raises(FrozenInstanceError):
        result.components[0].sha = ""


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", True),
        ("schema_version", 1.0),
        ("schema_version", 2),
        ("schema_version", "1"),
        ("release_id", "  "),
        ("release_id", None),
        ("manifest_type", "other"),
        ("manifest_type", []),
        ("components", []),
        ("created_at", "2025-01-01T12:00:00+01:99"),
        ("components", {}),
        ("created_at", "2025-01-01"),
        ("created_at", None),
        ("created_at", "2025-02-29T00:00:00Z"),
        ("created_at", "2025-01-01T24:00:00Z"),
        ("created_at", "2025-01-01T00:00:00"),
        ("extra", 0),
    ],
)
def test_invalid_field(data, key, value):
    data[key] = value
    with pytest.raises(ManifestError, match=re.escape(f"input.{key}")):
        parse_manifest(data, "input")


@pytest.mark.parametrize(
    "key", ["schema_version", "release_id", "manifest_type", "created_at", "components"]
)
def test_missing_field(data, key):
    del data[key]
    with pytest.raises(ManifestError, match=re.escape(f"input.{key}")):
        parse_manifest(data, "input")


@pytest.mark.parametrize(
    "key,value",
    [
        ("name", ""),
        ("name", "../abc"),
        ("name", "a b"),
        ("name", 5),
        ("sha", "a" * 39),
        ("sha", "a" * 41),
        ("sha", "g" * 40),
        ("sha", None),
        ("repository", " "),
        ("repository", 2),
        ("extra", False),
    ],
)
def test_invalid_component(data, key, value):
    data["components"][0][key] = value
    with pytest.raises(ManifestError, match=re.escape(f"input.components[0].{key}")):
        parse_manifest(data, "input")


@pytest.mark.parametrize("key", ["name", "sha"])
def test_missing_component_field(data, key):
    del data["components"][0][key]
    with pytest.raises(ManifestError, match=re.escape(f"input.components[0].{key}")):
        parse_manifest(data, "input")


def test_duplicate_component(data):
    data["components"] *= 2
    with pytest.raises(ManifestError, match=re.escape("input.components[1].name")):
        parse_manifest(data, "input")


def test_invalid_objects(data):
    with pytest.raises(ManifestError, match="input"):
        parse_manifest([], "input")
    data["components"] = [None]
    with pytest.raises(ManifestError, match=re.escape("input.components[0]")):
        parse_manifest(data, "input")


@pytest.mark.parametrize(
    "raw,key",
    [
        (b'{"schema_version":1,"schema_version":2}', "schema_version"),
        (b'{"components":[{"sha":1,"sha":2}]}', "sha"),
    ],
)
def test_duplicate_keys(tmp_path, raw, key):
    path = tmp_path / "dup.json"
    path.write_bytes(raw)
    with pytest.raises(ManifestError, match=re.escape(str(path)) + ".*duplicate.*" + key):
        load_manifest(path)


@pytest.mark.parametrize("raw", [None, b"{", b"\xff", b"{}"])
def test_read_errors(tmp_path, raw):
    path = tmp_path / "invalid.json"
    if raw is not None:
        path.write_bytes(raw)
    with pytest.raises(ManifestError, match=re.escape(str(path))):
        load_manifest(path)


def test_equivalent_formats(data, repo, tmp_path):
    first = repo.commit("base", "a")
    second = repo.commit("next", "b")

    def versions(sha):
        entry = {"name": "api", "sha": sha.upper(), "repository": "org/api"}
        array = parse_manifest({**data, "components": [entry]})
        path = tmp_path / "mapped.json"
        path.write_text(
            json.dumps({**data, "components": {"api": {"commit": sha, "repository": "org/api"}}})
        )
        mapped = load_manifest(path)
        assert array == mapped
        return array, mapped

    a, b = versions(first)
    c, d = versions(second)
    paths = {"api": repo.path}
    assert render_json(compare_manifests(a, c, paths)) == render_json(
        compare_manifests(b, d, paths)
    )


@pytest.mark.parametrize(
    "mapping",
    [
        {"bad name": {"commit": "1" * 40}},
        {"api": {"sha": "1" * 40}},
        {"api": {"commit": "g" * 40}},
        {"api": {"commit": "1" * 39}},
        {"api": {"commit": "1" * 40, "repository": " "}},
        {"api": {"commit": "1" * 40, "name": "api"}},
        {"api": None},
    ],
)
def test_invalid_mapping(data, mapping):
    with pytest.raises(ManifestError, match="<memory>.components"):
        parse_manifest({**data, "components": mapping})


def test_duplicate_mapping(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text('{"components":{"api":{},"api":{}}}')
    with pytest.raises(ManifestError, match="duplicate JSON key 'api'"):
        load_manifest(path)
