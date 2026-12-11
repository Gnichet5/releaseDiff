import json
import runpy
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

from releasediff.engine import compare_manifests
from releasediff.git_ops import is_checkout_root
from releasediff.manifest import load_manifest
from releasediff.renderers import render_json

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "generate_demo.py"
VERSIONS = ("v1", "v2", "v3")


def generate(output):
    subprocess.run([sys.executable, str(SCRIPT), str(output)], check=True)


def repo_commits(repo_dir: Path) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--reverse", "--format=%H"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    return out.splitlines()


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    output = tmp_path_factory.mktemp("checkout demo")
    generate(output)
    return output


def embedded(page):
    start = '<script type="application/json" id="reports">'
    return json.loads(page.split(start, 1)[1].split("</script>", 1)[0])


def test_demo_reproducible(demo, tmp_path):
    generate(tmp_path)
    for version in VERSIONS:
        path = f"{version}.json"
        assert (demo / path).read_bytes() == (tmp_path / path).read_bytes()
        assert load_manifest(tmp_path / path).manifest_type == "deploy"
    assert (demo / "index.html").read_bytes() == (tmp_path / "index.html").read_bytes()
    note = tmp_path / "repos" / "api" / "local.txt"
    note.write_text("local")
    generate(tmp_path)
    assert note.read_text() == "local"


def test_conflict_preserves_user_file(tmp_path):
    manifest = tmp_path / "v1.json"
    manifest.write_text("local")
    with pytest.raises(FileExistsError):
        runpy.run_path(str(SCRIPT))["generate"](tmp_path)
    assert manifest.read_text() == "local"


def test_all_reports(demo):
    repos = {name: demo / "repos" / name for name in ("api", "admin", "frontend")}
    assert all(is_checkout_root(repo) for repo in repos.values())
    page = (demo / "index.html").read_text(encoding="utf8")
    reports = embedded(page)
    assert len(reports) == 9
    for base, target in product(VERSIONS, repeat=2):
        key = f"{base}-{target}"
        expected = compare_manifests(
            load_manifest(demo / f"{base}.json"),
            load_manifest(demo / f"{target}.json"),
            repos,
        )
        actual = json.loads((demo / "reports" / f"{key}.json").read_bytes())
        assert actual == reports[key] == json.loads(render_json(expected))
        assert actual["evidence_complete"]
        if base == target:
            assert actual["verdict"] == "IDENTICAL"
    assert reports["v1-v3"]["verdict"] == "FORWARD"
    correction = reports["v2-v3"]
    assert correction["verdict"] == "MIXED_ROLLBACK"
    changes = {c["name"]: c for c in correction["components"]}
    assert len(changes["admin"]["entered"]) == 2
    assert len(changes["api"]["exited"]) == 1
    assert changes["frontend"]["state"] == "UNCHANGED"
    assert changes["admin"]["diff_stat"] and changes["api"]["diff_stat"]


def test_independent_expected_matrix(demo):
    a0, a1 = repo_commits(demo / "repos" / "api")
    b0, b1, b2 = repo_commits(demo / "repos" / "admin")
    (c0,) = repo_commits(demo / "repos" / "frontend")

    # Literal reference table: (verdict, {component: (state, base, target, entered, exited)})
    expected_matrix = {
        "v1-v1": (
            "IDENTICAL",
            {
                "admin": ("UNCHANGED", b0, b0, [], []),
                "api": ("UNCHANGED", a0, a0, [], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v1-v2": (
            "FORWARD",
            {
                "admin": ("UNCHANGED", b0, b0, [], []),
                "api": ("FORWARD", a0, a1, [a1], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v1-v3": (
            "FORWARD",
            {
                "admin": ("FORWARD", b0, b2, [b1, b2], []),
                "api": ("UNCHANGED", a0, a0, [], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v2-v1": (
            "CLEAN_ROLLBACK",
            {
                "admin": ("UNCHANGED", b0, b0, [], []),
                "api": ("ROLLBACK", a1, a0, [], [a1]),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v2-v2": (
            "IDENTICAL",
            {
                "admin": ("UNCHANGED", b0, b0, [], []),
                "api": ("UNCHANGED", a1, a1, [], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v2-v3": (
            "MIXED_ROLLBACK",
            {
                "admin": ("FORWARD", b0, b2, [b1, b2], []),
                "api": ("ROLLBACK", a1, a0, [], [a1]),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v3-v1": (
            "CLEAN_ROLLBACK",
            {
                "admin": ("ROLLBACK", b2, b0, [], [b1, b2]),
                "api": ("UNCHANGED", a0, a0, [], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v3-v2": (
            "MIXED_ROLLBACK",
            {
                "admin": ("ROLLBACK", b2, b0, [], [b1, b2]),
                "api": ("FORWARD", a0, a1, [a1], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
        "v3-v3": (
            "IDENTICAL",
            {
                "admin": ("UNCHANGED", b2, b2, [], []),
                "api": ("UNCHANGED", a0, a0, [], []),
                "frontend": ("UNCHANGED", c0, c0, [], []),
            },
        ),
    }

    page = (demo / "index.html").read_text(encoding="utf-8")
    assert 'lang="en"' not in page
    assert "Compare entregas entre múltiplos repositórios Git." in page
    assert "python examples/generate_demo.py demo" in page
    assert 'investigate("v2", false)' in page

    reports = embedded(page)
    assert set(reports) == set(expected_matrix)
    for key, (verdict, comp_table) in expected_matrix.items():
        file_report = json.loads((demo / "reports" / f"{key}.json").read_text(encoding="utf-8"))
        for source in (file_report, reports[key]):
            assert source["verdict"] == verdict
            assert source["evidence_complete"] is True
            observed = {
                c["name"]: (
                    c["state"],
                    c["base_sha"],
                    c["target_sha"],
                    [item["sha"] for item in c["entered"]],
                    [item["sha"] for item in c["exited"]],
                )
                for c in source["components"]
            }
            assert observed == comp_table


def test_commit_text_is_inert(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    subject = 'edição | `pedido` & "</script><script>alert(1)</script>"'
    api = module["HISTORY"]["api"]
    api[1] = (subject, api[1][1])
    module["generate"](tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf8")
    assert "<script>alert(1)" not in page
    components = embedded(page)["v1-v2"]["components"]
    api_report = next(c for c in components if c["name"] == "api")
    assert api_report["entered"][0]["subject"] == subject
