import html
import json
import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest

from releasediff import git_ops as git
from releasediff.cli import main as cli_main
from releasediff.engine import MigrationFinding, compare_manifests
from releasediff.manifest import ComponentSpec, ReleaseManifest, load_manifest
from releasediff.renderers import render_json, render_markdown, render_terminal


def run_cli(folder, *args):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe, 'Instale o projeto com pip install -e ".[dev]"'
    return subprocess.run(
        [exe, *args],
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def write_manifest(path, release_id, **components):
    payload = {
        "schema_version": 1,
        "release_id": release_id,
        "manifest_type": "deploy",
        "created_at": "2026-12-10T12:00:00Z",
        "components": {name: {"commit": sha} for name, sha in components.items()},
    }
    path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")


def mem_manifest(release_id="r", **components):
    return ReleaseManifest(
        1,
        release_id,
        "deploy",
        "2026-12-10T12:00:00Z",
        tuple(ComponentSpec(name, sha) for name, sha in components.items()),
    )


def add_file(repo, rel_path: str, content: str, subject: str) -> str:
    full = repo.path / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8", newline="\n")
    repo.git("add", rel_path)
    repo.git("commit", "-m", subject)
    return repo.git("rev-parse", "HEAD")


def test_rollback_identical_trees_laravel_migration(repo, tmp_path):
    a = repo.commit("feat: baseline checkout", "ok\n")

    mig_rel = "database/migrations/2026_12_10_add_payment_status.php"
    b = add_file(
        repo,
        mig_rel,
        "<?php\n// add payment_status\n",
        "feat(db): add payment status migration",
    )

    repo.git("rm", mig_rel)
    repo.git("commit", "-m", "chore(db): remove migration file after squashing")
    c = repo.git("rev-parse", "HEAD")

    assert repo.git("rev-parse", f"{a}^{{tree}}") == repo.git("rev-parse", f"{c}^{{tree}}")

    write_manifest(tmp_path / "c.json", "c", api=c)
    write_manifest(tmp_path / "a.json", "a", api=a)

    json_proc = run_cli(
        tmp_path,
        "compare",
        "c.json",
        "a.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
    )
    assert json_proc.returncode == 0 and json_proc.stderr == ""
    report = json.loads(json_proc.stdout)
    assert report["verdict"] == "CLEAN_ROLLBACK"
    assert report["evidence_complete"] is True
    (api_comp,) = report["components"]
    assert api_comp["state"] == "ROLLBACK"
    assert api_comp["diff_stat"] == ""
    assert [item["sha"] for item in api_comp["exited"]] == [b, c]
    assert api_comp["migration_risk"] == {
        "error": None,
        "findings": [
            {"paths": [mig_rel], "sha": b},
            {"paths": [mig_rel], "sha": c},
        ],
        "state": "COMPLETE",
    }

    term_proc = run_cli(
        tmp_path, "compare", "c.json", "a.json", "--repo", f"api={repo.path}"
    )
    assert term_proc.returncode == 0 and term_proc.stderr == ""
    assert "api — voltou (ROLLBACK)" in term_proc.stdout
    assert "Confira o schema do banco antes de concluir o rollback." in term_proc.stdout
    assert f"Commit que saiu: {b[:12]} · {mig_rel}" in term_proc.stdout
    assert f"Commit que saiu: {c[:12]} · {mig_rel}" in term_proc.stdout

    md_proc = run_cli(
        tmp_path,
        "compare",
        "c.json",
        "a.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "markdown",
    )
    assert md_proc.returncode == 0 and md_proc.stderr == ""
    rendered_md = html.unescape(md_proc.stdout)
    assert "Confira o schema do banco antes de concluir o rollback." in rendered_md
    assert f"Commit que saiu: {b[:12]} · {mig_rel}" in rendered_md
    assert f"Commit que saiu: {c[:12]} · {mig_rel}" in rendered_md


def test_diverged_migration_entered_vs_exited(repo, tmp_path):
    common = repo.commit("root", "base\n")

    left = add_file(repo, "src/app.py", "print('left')\n", "feat: app change only")

    repo.git("checkout", "-q", "-b", "right-branch", common)
    mig_path = "alembic/versions/20261210_01_add_orders.py"
    right = add_file(repo, mig_path, "revision = '01'\n", "feat(db): alembic revision")

    write_manifest(tmp_path / "left.json", "left", api=left)
    write_manifest(tmp_path / "right.json", "right", api=right)

    # 1) left -> right: migration is ONLY in entered; exited has no migration.
    entered_only = run_cli(
        tmp_path,
        "compare",
        "left.json",
        "right.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
    )
    assert entered_only.returncode == 0
    r1 = json.loads(entered_only.stdout)
    assert r1["verdict"] == "DIVERGED" and r1["evidence_complete"] is True
    (comp1,) = r1["components"]
    assert comp1["state"] == "DIVERGED"
    assert [c["sha"] for c in comp1["entered"]] == [right]
    assert [c["sha"] for c in comp1["exited"]] == [left]
    assert comp1["migration_risk"] == {
        "error": None,
        "findings": [],
        "state": "COMPLETE",
    }
    term1 = run_cli(
        tmp_path, "compare", "left.json", "right.json", "--repo", f"api={repo.path}"
    )
    assert "Confira o schema do banco" not in term1.stdout
    assert "Commit que saiu:" not in term1.stdout

    # 2) right -> left: migration IS in exited.
    in_exited = run_cli(
        tmp_path,
        "compare",
        "right.json",
        "left.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
    )
    assert in_exited.returncode == 0
    r2 = json.loads(in_exited.stdout)
    assert r2["verdict"] == "DIVERGED" and r2["evidence_complete"] is True
    (comp2,) = r2["components"]
    assert comp2["state"] == "DIVERGED"
    assert comp2["migration_risk"] == {
        "error": None,
        "findings": [{"paths": [mig_path], "sha": right}],
        "state": "COMPLETE",
    }
    term2 = run_cli(
        tmp_path, "compare", "right.json", "left.json", "--repo", f"api={repo.path}"
    )
    assert "Confira o schema do banco" in term2.stdout
    assert f"Commit que saiu: {right[:12]} · {mig_path}" in term2.stdout


def test_directory_boundaries_repeatable_override_and_python_api(repo, tmp_path):
    a = repo.commit("base", "init\n")
    # Lookalike directory and root file named 'migrations' must NOT match 'migrations/'.
    add_file(repo, "migrations_backup/001_old.sql", "SELECT 1;\n", "backup dir")
    add_file(repo, "migrations", "not a directory\n", "root file named migrations")
    add_file(repo, "services/api/migrations/001_nested.sql", "SELECT 1;\n", "nested")
    b_clean = repo.git("rev-parse", "HEAD")

    clean_res = compare_manifests(
        mem_manifest("b", api=b_clean),
        mem_manifest("a", api=a),
        {"api": repo.path},
    )
    assert clean_res.components[0].migration_risk.state == "COMPLETE"
    assert clean_res.components[0].migration_risk.findings == ()

    # Now touch default db/migrate/ AND two custom directories.
    repo.git("rm", "migrations")
    repo.git("commit", "-m", "remove root file named migrations")
    c_default = add_file(
        repo, "db/migrate/20261210_create_invoices.rb", "class CreateInvoices; end\n", "rails mig"
    )
    c_custom1 = add_file(repo, "sql/changes/V1__init.sql", "CREATE TABLE t;\n", "flyway")
    c_custom2 = add_file(repo, "ops/ddl/002_idx.sql", "CREATE INDEX i;\n", "ops ddl")

    write_manifest(tmp_path / "tip.json", "tip", api=c_custom2)
    write_manifest(tmp_path / "base.json", "base", api=a)

    # Default invocation detects ONLY db/migrate/..., ignoring sql/changes and ops/ddl.
    default_proc = run_cli(
        tmp_path,
        "compare",
        "tip.json",
        "base.json",
        "--repo",
        f"api={repo.path}",
        "--format",
        "json",
    )
    default_findings = json.loads(default_proc.stdout)["components"][0]["migration_risk"][
        "findings"
    ]
    assert default_findings == [
        {"paths": ["db/migrate/20261210_create_invoices.rb"], "sha": c_default}
    ]

    # Repeatable --migration-dir replaces defaults for that invocation.
    override_proc = run_cli(
        tmp_path,
        "compare",
        "tip.json",
        "base.json",
        "--repo",
        f"api={repo.path}",
        "--migration-dir",
        "./sql/changes/",
        "--migration-dir",
        "ops/ddl",
        "--format",
        "json",
    )
    assert override_proc.returncode == 0
    override_findings = json.loads(override_proc.stdout)["components"][0]["migration_risk"][
        "findings"
    ]
    assert override_findings == [
        {"paths": ["sql/changes/V1__init.sql"], "sha": c_custom1},
        {"paths": ["ops/ddl/002_idx.sql"], "sha": c_custom2},
    ]

    api_path_obj = compare_manifests(
        mem_manifest("tip", api=c_custom2),
        mem_manifest("base", api=a),
        {"api": repo.path},
        migration_dirs=[Path("ops") / "ddl"],
    )
    assert api_path_obj.components[0].migration_risk.findings == (
        MigrationFinding(c_custom2, ("ops/ddl/002_idx.sql",)),
    )

    # Python API guard against passing a single str instead of a sequence.
    with pytest.raises(TypeError):
        compare_manifests(
            mem_manifest("tip", api=c_custom2),
            mem_manifest("base", api=a),
            {"api": repo.path},
            migration_dirs="sql/changes",  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "bad_dir",
    ["", "   ", ".", "./", "/", "/migrations", "../migrations", "db/../migrations", "C:/mig"],
)
def test_invalid_migration_dir_cli(tmp_path, bad_dir):
    write_manifest(tmp_path / "a.json", "a", api="1" * 40)
    proc = run_cli(
        tmp_path, "compare", "a.json", "a.json", "--migration-dir", bad_dir
    )
    assert proc.returncode == 1 and proc.stdout == "" and "--migration-dir" in proc.stderr


def test_rename_out_of_into_and_within_observed_directory(repo):
    a = add_file(repo, "migrations/001_init.sql", "CREATE TABLE users (id INT);\n", "add mig")

    # 1) Rename OUT of observed directory migrations/ into migrations_backup/
    (repo.path / "migrations_backup").mkdir()
    repo.git("mv", "migrations/001_init.sql", "migrations_backup/001_init.sql")
    repo.git("commit", "-m", "archive migration outside watched dir")
    b_out = repo.git("rev-parse", "HEAD")

    # 2) Rename INTO observed directory database/migrations/
    (repo.path / "database" / "migrations").mkdir(parents=True)
    repo.git(
        "mv",
        "migrations_backup/001_init.sql",
        "database/migrations/2026_01_init.sql",
    )
    repo.git("commit", "-m", "restore migration into watched dir")
    b_in = repo.git("rev-parse", "HEAD")

    # 3) Rename WITHIN observed directory database/migrations/
    repo.git(
        "mv",
        "database/migrations/2026_01_init.sql",
        "database/migrations/2026_02_renamed.sql",
    )
    repo.git("commit", "-m", "rename migration inside watched dir")
    b_within = repo.git("rev-parse", "HEAD")

    result = compare_manifests(
        mem_manifest("tip", api=b_within),
        mem_manifest("base", api=a),
        {"api": repo.path},
    )
    (comp,) = result.components
    assert comp.state == "ROLLBACK"
    assert comp.migration_risk.state == "COMPLETE"
    assert comp.migration_risk.findings == (
        MigrationFinding(b_out, ("migrations/001_init.sql",)),
        MigrationFinding(b_in, ("database/migrations/2026_01_init.sql",)),
        MigrationFinding(
            b_within,
            (
                "database/migrations/2026_01_init.sql",
                "database/migrations/2026_02_renamed.sql",
            ),
        ),
    )


def test_merge_first_parent_and_real_root_commit(repo):
    # Case A: mainline already has a migration (a2); feature branch (feat) only edits app.py.
    # Merging feat into a2 (first parent = a2) and rolling back M -> a2 must NOT false-alarm.
    a1 = repo.commit("a1", "v1\n")
    a2 = add_file(repo, "migrations/001_main.sql", "CREATE TABLE main_t;\n", "main mig")

    repo.git("checkout", "-q", "-b", "feat-no-mig", a1)
    feat_app = add_file(repo, "app.py", "print('feat')\n", "feat code")

    repo.git("checkout", "-q", "main")
    repo.git("merge", "--no-ff", "-m", "merge feat without migration", feat_app)
    m_clean = repo.git("rev-parse", "HEAD")

    clean_rollback = compare_manifests(
        mem_manifest("m", api=m_clean),
        mem_manifest("a2", api=a2),
        {"api": repo.path},
    )
    assert clean_rollback.components[0].state == "ROLLBACK"
    assert clean_rollback.components[0].migration_risk.state == "COMPLETE"
    assert clean_rollback.components[0].migration_risk.findings == ()

    # Case B: feature branch adds a migration and is merged into m_clean (first parent = m_clean).
    repo.git("checkout", "-q", "-b", "feat-with-mig", a2)
    feat_mig = add_file(
        repo, "migrations/002_feat.sql", "ALTER TABLE main_t ADD col INT;\n", "feat mig"
    )
    repo.git("checkout", "-q", "main")
    repo.git("merge", "--no-ff", "-m", "merge feat with migration", feat_mig)
    m_risky = repo.git("rev-parse", "HEAD")

    risky_rollback = compare_manifests(
        mem_manifest("m2", api=m_risky),
        mem_manifest("m1", api=m_clean),
        {"api": repo.path},
    )
    (comp_b,) = risky_rollback.components
    assert comp_b.state == "ROLLBACK"
    assert comp_b.migration_risk.findings == (
        MigrationFinding(feat_mig, ("migrations/002_feat.sql",)),
        MigrationFinding(m_risky, ("migrations/002_feat.sql",)),
    )

    # Case C: unrelated real root commit with a migration merged via --allow-unrelated-histories.
    repo.git("checkout", "-q", "--orphan", "orphan-mig")
    repo.git("rm", "-rf", ".")
    orphan_root = add_file(
        repo, "migrations/003_root.sql", "CREATE TABLE imported;\n", "real root mig"
    )
    repo.git("checkout", "-q", "main")
    repo.git(
        "merge",
        "--allow-unrelated-histories",
        "--no-ff",
        "-m",
        "merge unrelated migration root",
        orphan_root,
    )
    m_orphan = repo.git("rev-parse", "HEAD")

    orphan_rollback = compare_manifests(
        mem_manifest("m3", api=m_orphan),
        mem_manifest("m2", api=m_risky),
        {"api": repo.path},
    )
    (comp_c,) = orphan_rollback.components
    assert comp_c.state == "ROLLBACK"
    assert comp_c.migration_risk.state == "COMPLETE"
    assert comp_c.migration_risk.findings == (
        MigrationFinding(orphan_root, ("migrations/003_root.sql",)),
        MigrationFinding(m_orphan, ("migrations/003_root.sql",)),
    )


def test_shallow_insufficient_and_sufficient_history(partial_ancestry, repo, tmp_path):
    _, shallow, a, b, _ = partial_ancestry
    write_manifest(tmp_path / "b.json", "b", api=b)
    write_manifest(tmp_path / "a.json", "a", api=a)

    # Insufficient shallow history (b -> a): exit 2, component INDETERMINATE, risk INCOMPLETE.
    proc = run_cli(
        tmp_path,
        "compare",
        "b.json",
        "a.json",
        "--repo",
        f"api={shallow}",
        "--format",
        "json",
    )
    assert proc.returncode == 2 and proc.stderr == ""
    data = json.loads(proc.stdout)
    assert data["verdict"] == "INDETERMINATE" and data["evidence_complete"] is False
    (comp,) = data["components"]
    assert comp["state"] == "INDETERMINATE"
    assert comp["reason"] == "SHALLOW_INCOMPLETE_HISTORY"
    assert comp["migration_risk"] == {
        "error": None,
        "findings": [],
        "state": "INCOMPLETE",
    }

    term = run_cli(tmp_path, "compare", "b.json", "a.json", "--repo", f"api={shallow}")
    md = run_cli(
        tmp_path,
        "compare",
        "b.json",
        "a.json",
        "--repo",
        f"api={shallow}",
        "--format",
        "markdown",
    )
    assert term.returncode == 2 and md.returncode == 2
    assert "Inspeção de migrações incompleta (INCOMPLETE)" in term.stdout
    assert "Inspeção de migrações incompleta (INCOMPLETE)" in md.stdout

    # Shallow boundary commit MUST NOT be treated as a real root commit by git_ops.
    boundaries = (shallow / ".git" / "shallow").read_text(encoding="ascii").splitlines()
    assert boundaries
    with pytest.raises(git.GitError, match="missing first parent"):
        git.commit_changed_paths(shallow, boundaries[0])

    # Sufficient shallow history (depth=2 on linear edit of an existing migration).
    lin_repo_dir = tmp_path / "linear-src"
    lin_repo_dir.mkdir()
    lin = type(repo)(lin_repo_dir)
    lin.git("init", "--template=", "--object-format=sha1", "-b", "main")
    add_file(lin, "migrations/000_old.sql", "SELECT 0;\n", "older")
    s1 = add_file(lin, "migrations/001_pay.sql", "SELECT 1;\n", "v1 mig")
    s2 = add_file(lin, "migrations/001_pay.sql", "SELECT 2;\n", "edit mig")
    shallow_ok = tmp_path / "shallow-ok"
    lin.git("clone", "--depth", "2", lin.path.as_uri(), str(shallow_ok))

    res_ok = compare_manifests(
        mem_manifest("s2", api=s2),
        mem_manifest("s1", api=s1),
        {"api": shallow_ok},
    )
    assert res_ok.verdict == "CLEAN_ROLLBACK" and res_ok.evidence_complete is True
    assert res_ok.components[0].migration_risk.state == "COMPLETE"
    assert res_ok.components[0].migration_risk.findings == (
        MigrationFinding(s2, ("migrations/001_pay.sql",)),
    )


def test_special_characters_in_migration_filenames(repo):
    a = repo.commit("base", "init\n")
    base_tree = repo.git("rev-parse", f"{a}^{{tree}}")

    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=repo.path,
        input=b"CREATE TABLE weird (id INT);\n",
        capture_output=True,
        check=True,
    ).stdout.decode("ascii").strip()

    weird_leaf = "2026 12\tstep\n01_|_<script>.sql"
    mig_tree = subprocess.run(
        ["git", "mktree", "-z"],
        cwd=repo.path,
        input=f"100644 blob {blob}\t{weird_leaf}\0".encode(),
        capture_output=True,
        check=True,
    ).stdout.decode("ascii").strip()

    base_entries = subprocess.run(
        ["git", "ls-tree", "-z", base_tree],
        cwd=repo.path,
        capture_output=True,
        check=True,
    ).stdout
    root_tree = subprocess.run(
        ["git", "mktree", "-z"],
        cwd=repo.path,
        input=base_entries + f"040000 tree {mig_tree}\tmigrations\0".encode(),
        capture_output=True,
        check=True,
    ).stdout.decode("ascii").strip()

    b = repo.git("commit-tree", root_tree, "-p", a, "-m", "add weird migration path")

    result = compare_manifests(
        mem_manifest("b", api=b),
        mem_manifest("a", api=a),
        {"api": repo.path},
    )
    expected_path = f"migrations/{weird_leaf}"
    parsed = json.loads(render_json(result))
    assert parsed["components"][0]["migration_risk"] == {
        "error": None,
        "findings": [{"paths": [expected_path], "sha": b}],
        "state": "COMPLETE",
    }

    term = render_terminal(result)
    assert "migrations/2026 12\\tstep\\n01_|_<script>.sql" in term

    md = render_markdown(result)
    assert "<script>" not in md
    assert html.unescape(md).count("migrations/2026 12\\tstep\\n01_|_<script>.sql") == 1


def test_five_commits_missing_intermediate_tree_isolates_failure_and_redacts_path(
    repo, tmp_path, capsys
):
    disposable_dir = tmp_path / "secret_disposable_5_checkout"
    disposable_dir.mkdir()
    disp = type(repo)(disposable_dir)
    disp.git("init", "--template=", "--object-format=sha1", "-b", "main")

    # 5 commits with 5 distinct root trees: c1 -> c2 -> c3 -> c4 -> c5
    c1 = add_file(disp, "app.py", "v = 1\n", "c1 baseline")
    c2 = add_file(disp, "migrations/001_before.sql", "CREATE TABLE before_t;\n", "c2 mig before")
    c3 = add_file(disp, "migrations/002_middle.sql", "CREATE TABLE middle_t;\n", "c3 mig middle")
    disp.git("rm", "migrations/002_middle.sql")
    c4 = add_file(disp, "app.py", "v = 4\n", "c4 app after middle")
    c5 = add_file(disp, "migrations/003_after.sql", "CREATE TABLE after_t;\n", "c5 mig after")

    trees = [disp.git("rev-parse", f"{sha}^{{tree}}") for sha in (c1, c2, c3, c4, c5)]
    assert len(set(trees)) == 5

    # Remove ONLY the intermediate root tree t3 in the disposable repository.
    t3 = trees[2]
    t3_obj = disposable_dir / ".git" / "objects" / t3[:2] / t3[2:]
    assert t3_obj.is_file()
    t3_obj.chmod(0o666)
    t3_obj.unlink()

    admin_dir = tmp_path / "admin_sibling"
    disp.git("init", "--template=", "--object-format=sha1", "-b", "main", str(admin_dir))
    admin = type(repo)(admin_dir)
    adm0 = admin.commit("adm0", "1\n")
    adm1 = admin.commit("adm1", "2\n")

    write_manifest(tmp_path / "from.json", "from", api=c5, admin=adm0)
    write_manifest(tmp_path / "to.json", "to", api=c1, admin=adm1)

    code = cli_main(
        [
            "compare",
            str(tmp_path / "from.json"),
            str(tmp_path / "to.json"),
            "--repo",
            f"api={disposable_dir}",
            "--repo",
            f"admin={admin.path}",
            "--format",
            "json",
        ]
    )
    out = capsys.readouterr()
    assert code == 0 and out.err == ""
    json_text = out.out
    report = json.loads(json_text)
    assert report["verdict"] == "MIXED_ROLLBACK"
    assert report["evidence_complete"] is True

    admin_comp, api_comp = report["components"]
    assert admin_comp["state"] == "FORWARD"
    assert admin_comp["migration_risk"] == {
        "error": None,
        "findings": [],
        "state": "NOT_APPLICABLE",
    }
    assert api_comp["state"] == "ROLLBACK"
    assert [item["sha"] for item in api_comp["exited"]] == [c2, c3, c4, c5]
    assert api_comp["diff_stat"]
    assert api_comp["migration_risk"]["state"] == "INCOMPLETE"
    assert c3[:12] in api_comp["migration_risk"]["error"]
    assert c4[:12] in api_comp["migration_risk"]["error"]
    # Findings proven before (c2) and after (c5) the missing intermediate tree are retained.
    assert api_comp["migration_risk"]["findings"] == [
        {"paths": ["migrations/001_before.sql"], "sha": c2},
        {"paths": ["migrations/003_after.sql"], "sha": c5},
    ]

    result_obj = compare_manifests(
        load_manifest(tmp_path / "from.json"),
        load_manifest(tmp_path / "to.json"),
        {"api": disposable_dir, "admin": admin.path},
    )
    term_text = render_terminal(result_obj)
    md_text = render_markdown(result_obj)

    for human in (term_text, html.unescape(md_text)):
        assert "Evidência: completa (apenas topologia; inspeção de migrações incompleta)" in human
        assert "Confira o schema do banco antes de concluir o rollback." in human
        assert f"Commit que saiu: {c2[:12]} · migrations/001_before.sql" in human
        assert f"Commit que saiu: {c5[:12]} · migrations/003_after.sql" in human
        assert "Inspeção de migrações incompleta (INCOMPLETE" in human

    # Never leak the absolute checkout path in any shareable report format.
    forbidden_fragments = {
        str(disposable_dir),
        disposable_dir.as_posix(),
        str(disposable_dir.resolve()),
        disposable_dir.resolve().as_posix(),
        "secret_disposable_5_checkout",
    }
    for shareable in (json_text, term_text, md_text):
        for fragment in forbidden_fragments:
            assert fragment not in shareable


def test_batched_inspection_empty_commits_and_process_scaling(repo, monkeypatch):
    c0 = repo.commit("c0", "init\n")
    # Build > 1 batch (300 commits) via fast-import including empty commits and migrations.
    n_commits = 300
    chunks: list[bytes] = []
    base_tree = repo.git("rev-parse", f"{c0}^{{tree}}")
    prev_sha = c0
    for i in range(1, n_commits + 1):
        ts = 1_760_000_000 + i
        subj = f"step {i}".encode()
        chunks.append(
            f"commit refs/heads/main\nmark :{i}\n"
            f"author Test <t@example.invalid> {ts} +0000\n"
            f"committer Test <t@example.invalid> {ts} +0000\n"
            f"data {len(subj)}\n".encode()
            + subj
            + b"\n"
        )
        if i == 1:
            chunks.append(f"from {prev_sha}\n".encode())
        else:
            chunks.append(f"from :{i - 1}\n".encode())
        if i % 15 == 0:
            # Empty commit (no file modifications, identical tree to parent!)
            pass
        elif i % 10 == 0:
            payload = f"SELECT {i};\n".encode()
            chunks.append(
                f"M 100644 inline migrations/{i:04d}.sql\ndata {len(payload)}\n".encode()
                + payload
                + b"\n"
            )
        else:
            payload = f"v = {i}\n".encode()
            chunks.append(
                f"M 100644 inline file.txt\ndata {len(payload)}\n".encode()
                + payload
                + b"\n"
            )
        chunks.append(b"\n")
    chunks.append(b"done\n")
    _git_bytes_raw(repo.path, "fast-import", "--quiet", "--done", stdin=b"".join(chunks))
    repo.git("checkout", "-q", "-f", "main")
    tip = repo.git("rev-parse", "HEAD")
    assert base_tree != repo.git("rev-parse", f"{tip}^{{tree}}")

    git_calls = 0
    real_run = subprocess.run

    def counting_run(cmd, *args, **kwargs):
        nonlocal git_calls
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git":
            git_calls += 1
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)
    res = compare_manifests(
        mem_manifest("tip", api=tip),
        mem_manifest("c0", api=c0),
        {"api": repo.path},
    )
    (comp,) = res.components
    assert comp.state == "ROLLBACK"
    assert len(comp.exited) == n_commits
    assert comp.migration_risk.state == "COMPLETE"
    expected_mig = sum(1 for i in range(1, n_commits + 1) if i % 15 != 0 and i % 10 == 0)
    assert len(comp.migration_risk.findings) == expected_mig
    # 300 commits in batches of 256 -> 2 batches (7 topological + 6 batch = 13 Git processes, vs 1,207 unbatched).
    assert git_calls <= 20


def test_existing_releases_fixture_verdicts_and_migration_states(releases):
    folder, _ = releases
    for base, expected_verdict, expected_api_mig_state in (
        ("v2", "MIXED_ROLLBACK", "COMPLETE"),
        ("v1", "FORWARD", "NOT_APPLICABLE"),
    ):
        proc = run_cli(
            folder,
            "compare",
            f"{base}.json",
            "v3.json",
            "--repo",
            "api=./srv api",
            "--format",
            "json",
        )
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert data["verdict"] == expected_verdict
        assert data["evidence_complete"] is True
        by_name = {c["name"]: c["migration_risk"] for c in data["components"]}
        assert by_name["admin"] == {
            "error": None,
            "findings": [],
            "state": "NOT_APPLICABLE",
        }
        assert by_name["frontend"] == {
            "error": None,
            "findings": [],
            "state": "NOT_APPLICABLE",
        }
        assert by_name["api"] == {
            "error": None,
            "findings": [],
            "state": expected_api_mig_state,
        }


def test_out_of_scope_component_states(repo):
    a = repo.commit("a", "1\n")
    b = repo.commit("b", "2\n")
    result = compare_manifests(
        mem_manifest("r1", removed=a, same=a, forward=a),
        mem_manifest("r2", added=b, same=a, forward=b),
        {"forward": repo.path},
    )
    assert result.verdict == "FORWARD" and result.evidence_complete is True
    by_name = {c.name: (c.state, c.migration_risk.state, c.migration_risk.findings) for c in result.components}
    assert by_name == {
        "added": ("ADDED", "NOT_APPLICABLE", ()),
        "forward": ("FORWARD", "NOT_APPLICABLE", ()),
        "removed": ("REMOVED", "NOT_APPLICABLE", ()),
        "same": ("UNCHANGED", "NOT_APPLICABLE", ()),
    }


def _git_bytes_raw(repo_path: Path, *args: str, stdin: bytes = b"") -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        input=stdin,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def _mktree_entries(repo_path: Path, entries: list[tuple[bytes, str, bytes]]) -> str:
    payload = b"".join(
        mode + b" " + obj_sha.encode("ascii") + b"\t" + name + b"\x00"
        for mode, obj_sha, name in entries
    )
    return _git_bytes_raw(repo_path, "mktree", "-z", stdin=payload).decode("ascii").strip()


def _unformat_rendered_path(rendered: str) -> bytes:
    out = bytearray()
    i = 0
    n = len(rendered)
    while i < n:
        ch = rendered[i]
        if ch != "\\":
            out.extend(ch.encode("utf-8"))
            i += 1
            continue
        assert i + 1 < n, f"Trailing backslash in {rendered!r}"
        nxt = rendered[i + 1]
        if nxt == "\\":
            out.append(0x5C)
            i += 2
        elif nxt == "n":
            out.append(0x0A)
            i += 2
        elif nxt == "r":
            out.append(0x0D)
            i += 2
        elif nxt == "t":
            out.append(0x09)
            i += 2
        elif nxt == "x":
            out.append(int(rendered[i + 2 : i + 4], 16))
            i += 4
        elif nxt == "u":
            out.extend(chr(int(rendered[i + 2 : i + 6], 16)).encode("utf-8"))
            i += 6
        elif nxt == "U":
            out.extend(chr(int(rendered[i + 2 : i + 10], 16)).encode("utf-8"))
            i += 10
        else:
            raise AssertionError(f"Unknown escape \\{nxt} in {rendered!r}")
    return bytes(out)


def test_cr_lf_crlf_distinct_migration_paths_in_same_commit(repo):
    parent = repo.commit("base", "v0\n")
    parent_tree = repo.git("rev-parse", f"{parent}^{{tree}}")
    base_ls = _git_bytes_raw(repo.path, "ls-tree", "-z", parent_tree)

    blob = (
        _git_bytes_raw(repo.path, "hash-object", "-w", "--stdin", stdin=b"SELECT 1;\n")
        .decode("ascii")
        .strip()
    )
    mig_tree = _mktree_entries(
        repo.path,
        [
            (b"100644 blob", blob, b"a\rb.sql"),
            (b"100644 blob", blob, b"a\nb.sql"),
            (b"100644 blob", blob, b"a\r\nb.sql"),
        ],
    )
    root_tree = (
        _git_bytes_raw(
            repo.path,
            "mktree",
            "-z",
            stdin=base_ls + f"040000 tree {mig_tree}\tmigrations\0".encode("ascii"),
        )
        .decode("ascii")
        .strip()
    )
    tip = repo.git("commit-tree", root_tree, "-p", parent, "-m", "add cr, lf, and crlf files")

    result = compare_manifests(
        mem_manifest("tip", api=tip),
        mem_manifest("parent", api=parent),
        {"api": repo.path},
    )
    (comp,) = result.components
    assert comp.state == "ROLLBACK"
    assert comp.migration_risk.state == "COMPLETE"
    assert len(comp.migration_risk.findings) == 1
    finding = comp.migration_risk.findings[0]
    raw_paths = {p.encode("utf-8", errors="surrogateescape") for p in finding.paths}
    assert len(finding.paths) == 3
    assert raw_paths == {
        b"migrations/a\rb.sql",
        b"migrations/a\nb.sql",
        b"migrations/a\r\nb.sql",
    }


def test_migration_dir_containing_cr_in_api_and_cli(repo, tmp_path):
    parent = repo.commit("base", "v0\n")
    parent_tree = repo.git("rev-parse", f"{parent}^{{tree}}")
    base_ls = _git_bytes_raw(repo.path, "ls-tree", "-z", parent_tree)

    blob = (
        _git_bytes_raw(repo.path, "hash-object", "-w", "--stdin", stdin=b"CREATE TABLE t;\n")
        .decode("ascii")
        .strip()
    )
    sub_tree = _mktree_entries(repo.path, [(b"100644 blob", blob, b"file.sql")])
    root_tree = (
        _git_bytes_raw(
            repo.path,
            "mktree",
            "-z",
            stdin=base_ls
            + b"040000 tree "
            + sub_tree.encode("ascii")
            + b"\tcustom\rdir\x00",
        )
        .decode("ascii")
        .strip()
    )
    tip = repo.git("commit-tree", root_tree, "-p", parent, "-m", "add custom CR dir migration")

    expected_path = "custom\rdir/file.sql"
    api_res = compare_manifests(
        mem_manifest("tip", api=tip),
        mem_manifest("parent", api=parent),
        {"api": repo.path},
        migration_dirs=["custom\rdir"],
    )
    assert api_res.components[0].migration_risk.state == "COMPLETE"
    assert api_res.components[0].migration_risk.findings == (
        MigrationFinding(tip, (expected_path,)),
    )

    write_manifest(tmp_path / "tip.json", "tip", api=tip)
    write_manifest(tmp_path / "parent.json", "parent", api=parent)
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe
    proc = subprocess.run(
        [
            exe,
            "compare",
            "tip.json",
            "parent.json",
            "--repo",
            f"api={repo.path}",
            "--migration-dir",
            "custom\rdir",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0 and proc.stderr == b""
    cli_data = json.loads(proc.stdout.decode("utf-8"))
    assert cli_data["components"][0]["migration_risk"] == {
        "error": None,
        "findings": [{"paths": [expected_path], "sha": tip}],
        "state": "COMPLETE",
    }


def test_raw_0xff_backslash_n_sha_like_markdown_and_round_trip(repo):
    parent = repo.commit("base", "v0\n")
    parent_tree = repo.git("rev-parse", f"{parent}^{{tree}}")
    base_ls = _git_bytes_raw(repo.path, "ls-tree", "-z", parent_tree)

    blob = (
        _git_bytes_raw(repo.path, "hash-object", "-w", "--stdin", stdin=b"SELECT 42;\n")
        .decode("ascii")
        .strip()
    )
    raw_leafs = [
        b"bad_\xff_byte.sql",
        b"with\ttab.sql",
        b"literal\\backslash.sql",
        b"literal\\n_vs_newline.sql",
        b"real\n_vs_newline.sql",
        b"deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        b":100644 100644 " + (b"a" * 40) + b" " + (b"b" * 40) + b" M",
        b"spaces and [md](x) | `code` *bold* _em_ <script>.sql",
    ]
    mig_tree = _mktree_entries(
        repo.path, [(b"100644 blob", blob, leaf) for leaf in raw_leafs]
    )
    root_tree = (
        _git_bytes_raw(
            repo.path,
            "mktree",
            "-z",
            stdin=base_ls + f"040000 tree {mig_tree}\tmigrations\0".encode("ascii"),
        )
        .decode("ascii")
        .strip()
    )
    tip = repo.git("commit-tree", root_tree, "-p", parent, "-m", "edge-case byte names")

    result = compare_manifests(
        mem_manifest("tip", api=tip),
        mem_manifest("parent", api=parent),
        {"api": repo.path},
    )
    expected_bytes = {b"migrations/" + leaf for leaf in raw_leafs}

    # 1) JSON round-trip in Python (including \udcff surrogateescape for 0xff)
    raw_json = render_json(result)
    assert "\\udcff" in raw_json
    decoded_json = json.loads(raw_json)
    json_paths = decoded_json["components"][0]["migration_risk"]["findings"][0]["paths"]
    assert {p.encode("utf-8", errors="surrogateescape") for p in json_paths} == expected_bytes

    # 2) Terminal presentation: no injected lines, distinct \n vs \\n, reversible round-trip
    term = render_terminal(result)
    term_commit_lines = [
        line.strip() for line in term.splitlines() if "Commit que saiu:" in line
    ]
    assert len(term_commit_lines) == len(raw_leafs)
    term_rendered_paths = [line.split(" · ", 1)[1] for line in term_commit_lines]
    assert "migrations/literal\\\\n_vs_newline.sql" in term_rendered_paths
    assert "migrations/real\\n_vs_newline.sql" in term_rendered_paths
    assert "migrations/bad_\\xff_byte.sql" in term_rendered_paths
    assert "migrations/with\\ttab.sql" in term_rendered_paths
    assert {_unformat_rendered_path(p) for p in term_rendered_paths} == expected_bytes

    # 3) Markdown presentation: GFM safe (<script> escaped), no injected lines, reversible round-trip
    md = render_markdown(result)
    assert "<script>" not in md
    md_commit_lines = [
        line for line in md.splitlines() if "Commit que saiu:" in line
    ]
    assert len(md_commit_lines) == len(raw_leafs)
    md_rendered_paths = [
        html.unescape(line.removeprefix("- ")).split(" · ", 1)[1]
        for line in md_commit_lines
    ]
    assert md_rendered_paths == term_rendered_paths
    assert {_unformat_rendered_path(p) for p in md_rendered_paths} == expected_bytes


def test_unicode_line_and_paragraph_separators_distinct_and_reversible(repo):
    parent = repo.commit("base", "v0\n")
    parent_tree = repo.git("rev-parse", f"{parent}^{{tree}}")
    base_ls = _git_bytes_raw(repo.path, "ls-tree", "-z", parent_tree)

    blob = (
        _git_bytes_raw(repo.path, "hash-object", "-w", "--stdin", stdin=b"SELECT 1;\n")
        .decode("ascii")
        .strip()
    )
    five_leafs = [
        b"a b.sql",
        "a\u2028b.sql".encode(),
        "a\u2029b.sql".encode(),
        b"a\\u2028b.sql",
        b"a\\u2029b.sql",
    ]
    mig_tree = _mktree_entries(
        repo.path, [(b"100644 blob", blob, leaf) for leaf in five_leafs]
    )
    root_tree = (
        _git_bytes_raw(
            repo.path,
            "mktree",
            "-z",
            stdin=base_ls + f"040000 tree {mig_tree}\tmigrations\0".encode("ascii"),
        )
        .decode("ascii")
        .strip()
    )
    tip = repo.git("commit-tree", root_tree, "-p", parent, "-m", "five unicode separator variants")

    result = compare_manifests(
        mem_manifest("tip", api=tip),
        mem_manifest("parent", api=parent),
        {"api": repo.path},
    )
    expected_bytes = {b"migrations/" + leaf for leaf in five_leafs}
    assert len(expected_bytes) == 5

    # 1) JSON preserves exact decoded identity for all 5 paths
    json_data = json.loads(render_json(result))
    json_paths = json_data["components"][0]["migration_risk"]["findings"][0]["paths"]
    assert len(json_paths) == 5 and len(set(json_paths)) == 5
    assert {p.encode("utf-8", errors="surrogateescape") for p in json_paths} == expected_bytes

    expected_rendered = {
        "migrations/a b.sql",
        "migrations/a\\u2028b.sql",
        "migrations/a\\u2029b.sql",
        "migrations/a\\\\u2028b.sql",
        "migrations/a\\\\u2029b.sql",
    }

    # 2) Terminal renders 5 distinct single-line paths and round-trips losslessly
    term = render_terminal(result)
    term_lines = [line.strip() for line in term.splitlines() if "Commit que saiu:" in line]
    assert len(term_lines) == 5
    term_paths = [line.split(" · ", 1)[1] for line in term_lines]
    assert len(set(term_paths)) == 5
    assert set(term_paths) == expected_rendered
    assert {_unformat_rendered_path(p) for p in term_paths} == expected_bytes

    # 3) Markdown renders 5 distinct single-line paths and round-trips losslessly
    md = render_markdown(result)
    md_lines = [line for line in md.splitlines() if "Commit que saiu:" in line]
    assert len(md_lines) == 5
    md_paths = [
        html.unescape(line.removeprefix("- ")).split(" · ", 1)[1]
        for line in md_lines
    ]
    assert len(set(md_paths)) == 5
    assert set(md_paths) == expected_rendered
    assert {_unformat_rendered_path(p) for p in md_paths} == expected_bytes
