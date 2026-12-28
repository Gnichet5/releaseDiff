"""Tests for releasediff snapshot, CI/CD policy gates, and native Markdown summaries."""

import json
import os
import re
import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest

import releasediff
from releasediff import (
    PolicyViolation,
    create_snapshot,
    discover_checkouts,
    evaluate_policy_gates,
    load_manifest,
    parse_manifest,
)
from releasediff.engine import ComparisonResult, ComponentResult, compare_manifests
from releasediff.git_ops import head_commit, normalize_remote_repository
from releasediff.renderers import render_markdown


def run_cli(folder: Path, *args: str, env: dict[str, str] | None = None):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe, 'Instale o projeto com pip install -e ".[dev]"'
    return subprocess.run(
        [exe, *args],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def init_repo(base_repo, path: Path):
    path.mkdir(parents=True, exist_ok=True)
    child = type(base_repo)(path)
    child.git("init", "--template=", "--object-format=sha1", "-b", "main")
    return child


def add_file(repo, rel_path: str, content: str, subject: str) -> str:
    full = repo.path / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8", newline="\n")
    repo.git("add", rel_path)
    repo.git("commit", "-m", subject)
    return repo.git("rev-parse", "HEAD")


def write_manifest(path: Path, release_id: str, **components: str) -> None:
    payload = {
        "schema_version": 1,
        "release_id": release_id,
        "manifest_type": "deploy",
        "created_at": "2026-12-27T12:00:00Z",
        "components": {name: {"commit": sha} for name, sha in components.items()},
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------------------
# releasediff snapshot
# ---------------------------------------------------------------------------


def test_snapshot_single_repo_stdout_and_defaults(repo, tmp_path):
    sha = repo.commit("feat: initial api", "v1\n")
    workdir = tmp_path / "workspace"
    workdir.mkdir()

    proc = run_cli(workdir, "snapshot", "v2026.12.27", "--repo", f"api={repo.path}")
    assert proc.returncode == 0 and proc.stderr == ""

    payload = json.loads(proc.stdout)
    assert payload["schema_version"] == 1
    assert payload["release_id"] == "v2026.12.27"
    assert payload["manifest_type"] == "deploy"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", payload["created_at"])
    assert payload["components"] == {"api": {"commit": sha}}

    validated = parse_manifest(payload)
    assert validated.components[0].sha == sha
    assert validated.components[0].repository is None


def test_snapshot_multi_repo_scan_override_and_sort_order(repo, tmp_path):
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    (repos_dir / "docs").mkdir()
    (repos_dir / "notes.txt").write_text("ignore me\n", encoding="utf-8")

    zeta_orig = init_repo(repo, repos_dir / "zeta")
    zeta_orig.commit("zeta old", "old\n")
    alpha = init_repo(repo, repos_dir / "alpha")
    alpha_sha = alpha.commit("alpha base", "a\n")

    zeta_override = init_repo(repo, tmp_path / "override-zeta")
    zeta_sha = zeta_override.commit("zeta new", "new\n")
    beta = init_repo(repo, tmp_path / "extra beta")
    beta_sha = beta.commit("beta base", "b\n")

    proc = run_cli(
        tmp_path,
        "snapshot",
        "build-42",
        "--type",
        "build",
        "--created-at",
        "2026-12-27T23:10:00Z",
        "--repo",
        f"zeta={zeta_override.path}",
        "--repo",
        f"beta={beta.path}",
    )
    assert proc.returncode == 0 and proc.stderr == ""

    payload = json.loads(proc.stdout)
    assert payload["manifest_type"] == "build"
    assert payload["created_at"] == "2026-12-27T23:10:00Z"
    assert list(payload["components"].keys()) == ["alpha", "beta", "zeta"]
    assert payload["components"] == {
        "alpha": {"commit": alpha_sha},
        "beta": {"commit": beta_sha},
        "zeta": {"commit": zeta_sha},
    }


def test_snapshot_with_remote_normalizes_urls_and_skips_local_paths(repo, tmp_path):
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()

    r_https = init_repo(repo, repos_dir / "api")
    s_https = r_https.commit("api init", "1\n")
    r_https.git("remote", "add", "origin", "https://github.com/Gnichet5/releaseDiff.git")

    r_ssh = init_repo(repo, repos_dir / "admin")
    s_ssh = r_ssh.commit("admin init", "1\n")
    r_ssh.git("remote", "add", "origin", "git@github.com:org/payments-admin.git")

    r_gitlab = init_repo(repo, repos_dir / "worker")
    s_gitlab = r_gitlab.commit("worker init", "1\n")
    r_gitlab.git(
        "remote", "add", "origin", "ssh://git@gitlab.example.com:2222/team/sub/worker.git"
    )

    r_local = init_repo(repo, repos_dir / "localonly")
    s_local = r_local.commit("local init", "1\n")
    r_local.git("remote", "add", "origin", r_https.path.as_uri())

    r_none = init_repo(repo, repos_dir / "noremote")
    s_none = r_none.commit("none init", "1\n")

    proc = run_cli(
        tmp_path,
        "snapshot",
        "v2026.12.27",
        "--repos-dir",
        str(repos_dir),
        "--with-remote",
    )
    assert proc.returncode == 0 and proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["components"] == {
        "admin": {"commit": s_ssh, "repository": "org/payments-admin"},
        "api": {"commit": s_https, "repository": "Gnichet5/releaseDiff"},
        "localonly": {"commit": s_local},
        "noremote": {"commit": s_none},
        "worker": {"commit": s_gitlab, "repository": "team/sub/worker"},
    }
    parsed = parse_manifest(payload)
    by_name = {c.name: c.repository for c in parsed.components}
    assert by_name["api"] == "Gnichet5/releaseDiff"
    assert by_name["localonly"] is None


@pytest.mark.parametrize(
    "raw_url,expected",
    [
        ("https://github.com/Gnichet5/releaseDiff.git", "Gnichet5/releaseDiff"),
        ("https://github.com/Gnichet5/releaseDiff/", "Gnichet5/releaseDiff"),
        ("https://user:token@github.com/org/api.git", "org/api"),
        ("http://git.internal:8080/org/service.git", "org/service"),
        ("git@github.com:org/api.git", "org/api"),
        ("git@gitlab.com:group/sub/repo", "group/sub/repo"),
        ("ssh://git@github.com:22/org/api.git", "org/api"),
        ("git://github.com/org/api.git", "org/api"),
        ("file:///tmp/repos/api", None),
        ("/tmp/repos/api", None),
        ("../repos/api", None),
        (r"C:\Users\dev\repos\api", None),
        ("C:/Users/dev/repos/api", None),
        ("https://github.com/only-one.git", None),
        ("https://github.com/org/../escape.git", None),
        ("  ", None),
    ],
)
def test_normalize_remote_repository(raw_url, expected):
    assert normalize_remote_repository(raw_url) == expected


def test_snapshot_out_file_lf_and_roundtrip_into_compare(repo, tmp_path):
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    api = init_repo(repo, repos_dir / "api")
    admin = init_repo(repo, repos_dir / "admin")

    a0 = api.commit("api baseline", "v1\n")
    b0 = admin.commit("admin baseline", "v1\n")
    v1_out = tmp_path / "manifests" / "v1.json"

    p1 = run_cli(
        tmp_path,
        "snapshot",
        "v1",
        "--repos-dir",
        str(repos_dir),
        "--out",
        str(v1_out),
    )
    assert p1.returncode == 0 and p1.stdout == "" and p1.stderr == ""
    raw_v1 = v1_out.read_bytes()
    assert b"\r\n" not in raw_v1 and raw_v1.endswith(b"\n")
    m1 = load_manifest(v1_out)
    assert {c.name: c.sha for c in m1.components} == {"admin": b0, "api": a0}

    # v2 adds a migration commit in api
    a1 = add_file(api, "migrations/001_orders.sql", "CREATE TABLE orders;\n", "add orders mig")
    v2_out = tmp_path / "manifests" / "v2.json"
    p2 = run_cli(
        tmp_path, "snapshot", "v2", "--repos-dir", str(repos_dir), "--out", str(v2_out)
    )
    assert p2.returncode == 0 and p2.stdout == "" and p2.stderr == ""

    # v3 rolls back api to a0 while advancing admin
    api.git("checkout", "-q", a0)
    b1 = admin.commit("admin feature", "v2\n")
    v3_out = tmp_path / "manifests" / "v3.json"
    p3 = run_cli(
        tmp_path, "snapshot", "v3", "--repos-dir", str(repos_dir), "--out", str(v3_out)
    )
    assert p3.returncode == 0 and p3.stdout == "" and p3.stderr == ""

    cmp_proc = run_cli(
        tmp_path,
        "compare",
        str(v2_out),
        str(v3_out),
        "--repos-dir",
        str(repos_dir),
        "--format",
        "json",
    )
    assert cmp_proc.returncode == 0 and cmp_proc.stderr == ""
    report = json.loads(cmp_proc.stdout)
    assert report["verdict"] == "MIXED_ROLLBACK"
    assert report["evidence_complete"] is True
    by_name = {c["name"]: c for c in report["components"]}
    assert by_name["admin"]["state"] == "FORWARD"
    assert [c["sha"] for c in by_name["admin"]["entered"]] == [b1]
    assert by_name["api"]["state"] == "ROLLBACK"
    assert [c["sha"] for c in by_name["api"]["exited"]] == [a1]
    assert by_name["api"]["migration_risk"]["findings"] == [
        {"paths": ["migrations/001_orders.sql"], "sha": a1}
    ]


def test_snapshot_linked_worktree(repo, tmp_path):
    sha = repo.commit("base commit", "hello\n")
    linked = tmp_path / "linked-api"
    repo.git("worktree", "add", "--detach", str(linked))
    assert (linked / ".git").is_file()
    assert head_commit(linked) == sha

    proc = run_cli(tmp_path, "snapshot", "wt-1", "--repo", f"api={linked}")
    assert proc.returncode == 0 and proc.stderr == ""
    data = json.loads(proc.stdout)
    assert data["components"] == {"api": {"commit": sha}}


def test_snapshot_errors(repo, tmp_path):
    sha = repo.commit("base", "1\n")
    assert sha

    # 1) Missing default repos/ and no --repo
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    p_missing = run_cli(empty_cwd, "snapshot", "v1")
    assert p_missing.returncode == 1 and p_missing.stdout == "" and "Erro" in p_missing.stderr

    # 2) Explicit missing --repos-dir even with --repo
    p_bad_dir = run_cli(
        empty_cwd,
        "snapshot",
        "v1",
        "--repos-dir",
        str(tmp_path / "does-not-exist"),
        "--repo",
        f"api={repo.path}",
    )
    assert p_bad_dir.returncode == 1 and p_bad_dir.stdout == ""

    # 3) Existing --repos-dir with no Git repos and no --repo
    no_git_parent = tmp_path / "no-git-parent"
    (no_git_parent / "plain").mkdir(parents=True)
    p_empty_dir = run_cli(empty_cwd, "snapshot", "v1", "--repos-dir", str(no_git_parent))
    assert p_empty_dir.returncode == 1 and p_empty_dir.stdout == ""

    # 4) Non-Git dir via --repo
    plain_dir = tmp_path / "not-git"
    plain_dir.mkdir()
    p_non_git = run_cli(empty_cwd, "snapshot", "v1", "--repo", f"api={plain_dir}")
    assert p_non_git.returncode == 1 and p_non_git.stdout == "" and "api" in p_non_git.stderr

    # 5) Nested subdirectory of a Git repo (not checkout root)
    nested = repo.path / "subdir"
    nested.mkdir()
    p_nested = run_cli(empty_cwd, "snapshot", "v1", "--repo", f"api={nested}")
    assert p_nested.returncode == 1 and p_nested.stdout == ""

    # 6) Unborn Git repo (zero commits)
    unborn = init_repo(repo, tmp_path / "unborn")
    p_unborn = run_cli(empty_cwd, "snapshot", "v1", "--repo", f"api={unborn.path}")
    assert p_unborn.returncode == 1 and p_unborn.stdout == "" and "api" in p_unborn.stderr

    # 7) Blank release_id and invalid --created-at must NOT write --out
    bad_out = tmp_path / "should-not-exist.json"
    p_blank = run_cli(
        empty_cwd, "snapshot", "   ", "--repo", f"api={repo.path}", "--out", str(bad_out)
    )
    assert p_blank.returncode == 1 and not bad_out.exists()

    p_stamp = run_cli(
        empty_cwd,
        "snapshot",
        "v1",
        "--repo",
        f"api={repo.path}",
        "--created-at",
        "2026-12-27",
        "--out",
        str(bad_out),
    )
    assert p_stamp.returncode == 1 and not bad_out.exists()

    # 8) Invalid component name discovered inside --repos-dir
    bad_parent = tmp_path / "bad-names"
    init_repo(repo, bad_parent / "bad name").commit("init", "x\n")
    p_bad_name = run_cli(empty_cwd, "snapshot", "v1", "--repos-dir", str(bad_parent))
    assert p_bad_name.returncode == 1 and "bad name" in p_bad_name.stderr


def test_snapshot_redirected_utf8_under_cp1252(repo, tmp_path):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    plain = tmp_path / "plain"
    plain.mkdir()
    proc = subprocess.run(
        [exe, "snapshot", "v1", "--repo", f"api={plain}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1 and proc.stdout == b""
    assert "válido" in proc.stderr.decode("utf-8")


# ---------------------------------------------------------------------------
# CI/CD Policy Gates (--fail-on and evaluate_policy_gates)
# ---------------------------------------------------------------------------


def test_fail_on_rollback_and_pure_json_stdout(releases):
    folder, _ = releases

    # MIXED_ROLLBACK (v2 -> v3): triggers --fail-on rollback with exit code 3.
    gate = run_cli(
        folder,
        "compare",
        "v2.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
        "--fail-on",
        "rollback",
    )
    assert gate.returncode == 3
    report = json.loads(gate.stdout)
    assert report["verdict"] == "MIXED_ROLLBACK"
    assert "Política violada (--fail-on)" in gate.stderr
    assert "rollback (api)" in gate.stderr

    # Same comparison with --fail-on diverged or --fail-on migration: no violation -> exit 0.
    ok_div = run_cli(
        folder,
        "compare",
        "v2.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
        "--fail-on",
        "diverged",
        "--fail-on",
        "migration",
    )
    assert ok_div.returncode == 0 and ok_div.stderr == ""

    # FORWARD (v1 -> v3) with --fail-on rollback: no violation -> exit 0.
    ok_fwd = run_cli(
        folder,
        "compare",
        "v1.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--fail-on",
        "rollback",
    )
    assert ok_fwd.returncode == 0 and ok_fwd.stderr == ""


def test_fail_on_diverged_and_migration(repo, tmp_path):
    common = repo.commit("root", "base\n")
    left = add_file(repo, "src/app.py", "left\n", "left code")

    repo.git("checkout", "-q", "-b", "branch-mig", common)
    right = add_file(repo, "alembic/versions/001.py", "rev = 1\n", "add alembic rev")

    write_manifest(tmp_path / "left.json", "left", api=left)
    write_manifest(tmp_path / "right.json", "right", api=right)

    # left -> right: DIVERGED, migration only entered (not exited).
    p_div = run_cli(
        tmp_path,
        "compare",
        "left.json",
        "right.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
        "--fail-on",
        "diverged",
    )
    assert p_div.returncode == 3
    assert json.loads(p_div.stdout)["verdict"] == "DIVERGED"
    assert "diverged (api)" in p_div.stderr

    p_no_mig = run_cli(
        tmp_path,
        "compare",
        "left.json",
        "right.json",
        "--repo",
        f"api={repo.path}",
        "--fail-on",
        "migration",
        "--fail-on",
        "rollback",
    )
    assert p_no_mig.returncode == 0 and p_no_mig.stderr == ""

    # right -> left: DIVERGED AND migration in exited -> both diverged & migration trigger.
    p_both = run_cli(
        tmp_path,
        "compare",
        "right.json",
        "left.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
        "--fail-on",
        "diverged",
        "--fail-on",
        "migration",
        "--fail-on",
        "diverged",
    )
    assert p_both.returncode == 3
    assert json.loads(p_both.stdout)["verdict"] == "DIVERGED"
    assert p_both.stderr.count("diverged (api)") == 1
    assert "migration (api)" in p_both.stderr


def test_fail_on_migration_rollback_identical_trees(repo, tmp_path):
    a = repo.commit("base", "v1\n")
    mig = "database/migrations/2026_12_27_add_col.sql"
    add_file(repo, mig, "ALTER TABLE t ADD c INT;\n", "add migration")
    repo.git("rm", mig)
    repo.git("commit", "-m", "prune migration")
    c = repo.git("rev-parse", "HEAD")

    write_manifest(tmp_path / "c.json", "c", api=c)
    write_manifest(tmp_path / "a.json", "a", api=a)

    proc = run_cli(
        tmp_path,
        "compare",
        "c.json",
        "a.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
        "--fail-on",
        "migration",
    )
    assert proc.returncode == 3
    report = json.loads(proc.stdout)
    assert report["verdict"] == "CLEAN_ROLLBACK"
    assert len(report["components"][0]["migration_risk"]["findings"]) == 2
    assert "migration (api)" in proc.stderr


def test_incomplete_evidence_takes_precedence_over_fail_on(releases):
    folder, _ = releases
    # Omit --repo api=... so api is REPO_UNAVAILABLE (INDETERMINATE).
    # Even if admin were rolling back (v3 -> v2), incomplete evidence must still exit 2.
    proc = run_cli(
        folder,
        "compare",
        "v3.json",
        "v2.json",
        "--format",
        "json",
        "--fail-on",
        "rollback",
    )
    assert proc.returncode == 2
    assert proc.stderr == ""
    data = json.loads(proc.stdout)
    assert data["verdict"] == "INDETERMINATE"
    assert data["evidence_complete"] is False


def test_evaluate_policy_gates_python_api(repo):
    a = repo.commit("a", "1\n")
    b = add_file(repo, "migrations/001.sql", "SELECT 1;\n", "mig")
    m_base = create_snapshot("v2", {"api": repo.path})
    repo.git("checkout", "-q", a)
    m_target = create_snapshot("v1", {"api": repo.path})
    assert m_base.components[0].sha == b

    result = compare_manifests(m_base, m_target, {"api": repo.path})
    assert releasediff.evaluate_policy_gates is evaluate_policy_gates
    assert evaluate_policy_gates(result, None) == ()
    assert evaluate_policy_gates(result, []) == ()
    assert evaluate_policy_gates(result, ["diverged"]) == ()
    assert evaluate_policy_gates(result, ["rollback", "migration", "rollback"]) == (
        PolicyViolation("rollback", ("api",)),
        PolicyViolation("migration", ("api",)),
    )

    with pytest.raises(TypeError):
        evaluate_policy_gates(result, "rollback")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown policy rule"):
        evaluate_policy_gates(result, ["unknown"])

    # Synthetic verdict-only ComparisonResult still triggers rollback / diverged.
    synthetic = ComparisonResult(
        "r1", "deploy", "r2", "deploy", "CLEAN_ROLLBACK", True, (ComponentResult("x", a, a, "UNCHANGED"),)
    )
    assert evaluate_policy_gates(synthetic, ["rollback"]) == (
        PolicyViolation("rollback", ()),
    )


def test_discover_checkouts_api(repo, tmp_path):
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    r1 = init_repo(repo, repos_dir / "api")
    r1.commit("c1", "1\n")
    r2 = init_repo(repo, tmp_path / "custom-web")
    r2.commit("c2", "2\n")

    found = discover_checkouts(repos_dir, {"web": r2.path})
    assert found == {"api": repos_dir / "api", "web": r2.path}


# ---------------------------------------------------------------------------
# Native Summary Outputs (--summary-file and --github-summary)
# ---------------------------------------------------------------------------


def test_summary_file_with_json_stdout_and_policy_gate(repo, tmp_path):
    a = repo.commit("base", "1\n")
    b = add_file(repo, "migrations/001_init.sql", "CREATE TABLE x;\n", "add mig")
    write_manifest(tmp_path / "v2.json", "v2", api=b)
    write_manifest(tmp_path / "v1.json", "v1", api=a)

    summary_path = tmp_path / "out" / "reports" / "summary.md"
    proc = run_cli(
        tmp_path,
        "compare",
        "v2.json",
        "v1.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
        "--summary-file",
        str(summary_path),
        "--fail-on",
        "migration",
    )
    assert proc.returncode == 3
    report = json.loads(proc.stdout)
    assert report["verdict"] == "CLEAN_ROLLBACK"
    assert "migration (api)" in proc.stderr

    expected_result = compare_manifests(
        load_manifest(tmp_path / "v2.json"),
        load_manifest(tmp_path / "v1.json"),
        {"api": repo.path},
    )
    raw = summary_path.read_bytes()
    assert b"\r\n" not in raw
    assert raw.decode("utf-8") == render_markdown(expected_result) + "\n"


def test_github_summary_appends_markdown_from_env(releases, tmp_path):
    folder, _ = releases
    gh_file = tmp_path / "gh" / "step_summary.md"
    gh_file.parent.mkdir(parents=True)
    gh_file.write_text("# Release Summary\n\n", encoding="utf-8", newline="\n")
    env = {**os.environ, "GITHUB_STEP_SUMMARY": str(gh_file)}

    p1 = run_cli(
        folder,
        "compare",
        "v2.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
        "--github-summary",
        env=env,
    )
    assert p1.returncode == 0 and p1.stderr == ""
    assert json.loads(p1.stdout)["verdict"] == "MIXED_ROLLBACK"

    p2 = run_cli(
        folder,
        "compare",
        "v1.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
        "--github-summary",
        env=env,
    )
    assert p2.returncode == 0 and p2.stderr == ""
    assert json.loads(p2.stdout)["verdict"] == "FORWARD"

    content = gh_file.read_text(encoding="utf-8")
    assert content.startswith("# Release Summary\n\n")
    assert "MIXED_ROLLBACK" in content
    assert "FORWARD" in content
    assert "| Componente | Situação |" in content


@pytest.mark.parametrize("summary_val", [None, "", "   "])
def test_github_summary_unset_warns_without_crashing(releases, summary_val):
    folder, _ = releases
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
    if summary_val is not None:
        env["GITHUB_STEP_SUMMARY"] = summary_val

    proc = run_cli(
        folder,
        "compare",
        "v1.json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
        "--github-summary",
        env=env,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["verdict"] == "FORWARD"
    assert "GITHUB_STEP_SUMMARY" in proc.stderr


def test_help_lists_new_subcommand_and_flags(tmp_path):
    root_help = run_cli(tmp_path, "--help")
    assert root_help.returncode == 0 and root_help.stderr == ""
    assert "compare" in root_help.stdout and "snapshot" in root_help.stdout

    cmp_help = run_cli(tmp_path, "compare", "--help")
    assert cmp_help.returncode == 0 and cmp_help.stderr == ""
    for flag in ("--fail-on", "--summary-file", "--github-summary"):
        assert flag in cmp_help.stdout

    snap_help = run_cli(tmp_path, "snapshot", "--help")
    assert snap_help.returncode == 0 and snap_help.stderr == ""
    for flag in ("--repos-dir", "--repo", "--type", "--created-at", "--with-remote", "--out"):
        assert flag in snap_help.stdout
