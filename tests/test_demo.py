import json
import runpy
import shlex
import shutil
import subprocess
import sys
import sysconfig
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
    cmd = ["git", "log", "--reverse", "--format=%H"]
    proc = subprocess.run(
        cmd,
        cwd=repo_dir,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"git log failed: command={cmd!r} cwd={repo_dir} "
            f"returncode={proc.returncode} stderr={proc.stderr.strip()!r}"
        )
    return proc.stdout.splitlines()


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


def embedded_migration(page):
    start = '<script type="application/json" id="migration-reports">'
    return json.loads(page.split(start, 1)[1].split("</script>", 1)[0])


def test_v01_shas_preserved_and_migration_scenario(demo):
    # Exact v0.1.0 public demo commit SHAs MUST remain unchanged.
    assert repo_commits(demo / "repos" / "api") == [
        "616366168a6200f518cbe06a5b246edca07119a4",
        "5d3e80b7bbdde2db0e057725e625b7e739881c8a",
    ]
    assert repo_commits(demo / "repos" / "admin") == [
        "85841231b68b8f5c41a19be9cc6ab5740c8481a5",
        "2a56c30b5247b8c0c0cb7ca09574eaa7fe58acbd",
        "53b70b9cd5be893787c9d964f7385db7f3e3a4c0",
    ]
    assert repo_commits(demo / "repos" / "frontend") == [
        "b0f6c44da318d6e67c34cd1973870a8d65838551",
    ]

    mig_root = demo / "migration"
    mig_repos = {name: mig_root / "repos" / name for name in ("api", "frontend")}
    assert all(is_checkout_root(r) for r in mig_repos.values())
    rev_a, rev_b, rev_c = repo_commits(mig_repos["api"])

    page = (demo / "index.html").read_text(encoding="utf-8")
    assert "Cenário 1 · Incidente no checkout (v0.1)" in page
    assert "Cenário 2 · Rollback com migração (v0.2)" in page
    mig_reports = embedded_migration(page)
    assert len(mig_reports) == 9

    c_to_a = mig_reports["c-a"]
    assert c_to_a == json.loads((mig_root / "reports" / "c-a.json").read_text(encoding="utf-8"))
    assert c_to_a["verdict"] == "CLEAN_ROLLBACK" and c_to_a["evidence_complete"] is True
    api_comp = next(c for c in c_to_a["components"] if c["name"] == "api")
    assert api_comp["state"] == "ROLLBACK"
    assert (api_comp["base_sha"], api_comp["target_sha"]) == (rev_c, rev_a)
    assert api_comp["diff_stat"] == ""
    assert api_comp["migration_risk"] == {
        "error": None,
        "findings": [
            {
                "paths": ["database/migrations/2026_12_10_add_payment_status.php"],
                "sha": rev_b,
            },
            {
                "paths": ["database/migrations/2026_12_10_add_payment_status.php"],
                "sha": rev_c,
            },
        ],
        "state": "COMPLETE",
    }


def test_repo_commits_diagnostic_on_failure(tmp_path):
    not_a_repo = tmp_path / "broken_repo_dir"
    not_a_repo.mkdir()
    with pytest.raises(AssertionError) as exc_info:
        repo_commits(not_a_repo)
    msg = str(exc_info.value)
    assert "['git', 'log', '--reverse', '--format=%H']" in msg
    assert str(not_a_repo) in msg
    assert "returncode=128" in msg
    assert "stderr=" in msg


def test_all_18_combinations_and_copyable_commands(demo):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe, 'Instale o projeto com pip install -e ".[dev]"'

    page = (demo / "index.html").read_text(encoding="utf-8")
    checkout_embedded = embedded(page)
    migration_embedded = embedded_migration(page)
    assert len(checkout_embedded) + len(migration_embedded) == 18

    # Execute all 18 copyable terminal commands from inside demo/ as instructed in the UI hint.
    for base, target in product(("v1", "v2", "v3"), repeat=2):
        key = f"{base}-{target}"
        copyable = f"releasediff compare {base}.json {target}.json"
        argv = [exe, *shlex.split(copyable)[1:], "--format", "json"]
        proc = subprocess.run(
            argv,
            cwd=demo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0 and proc.stderr == ""
        assert json.loads(proc.stdout) == checkout_embedded[key]

    for base, target in product(("a", "b", "c"), repeat=2):
        key = f"{base}-{target}"
        copyable = (
            f"releasediff compare migration/{base}.json migration/{target}.json "
            "--repos-dir migration/repos"
        )
        argv = [exe, *shlex.split(copyable)[1:], "--format", "json"]
        proc = subprocess.run(
            argv,
            cwd=demo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0 and proc.stderr == ""
        assert json.loads(proc.stdout) == migration_embedded[key]
