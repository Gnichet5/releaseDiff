import json

import pytest

from releasediff import git_ops as git
from releasediff.cli import main as cli_main
from releasediff.engine import _verdict, compare_manifests
from releasediff.manifest import ComponentSpec, ReleaseManifest


def manifest(version="v", kind="deploy", **components):
    return ReleaseManifest(
        1,
        version,
        kind,
        "2026-01-01T00:00:00Z",
        tuple(ComponentSpec(k, v) for k, v in components.items()),
    )


def single(path, base, target):
    result = compare_manifests(manifest(app=base), manifest(app=target), {"app": path})
    (component,) = result.components
    assert (component.base_sha, component.target_sha) == (base, target)
    assert result.evidence_complete == (component.reason is None)
    return component


def test_acceptance(repo, tmp_path):
    api0 = repo.commit("A0", "api\n")
    api1 = repo.commit("A1", "api\nnew\n")
    other = {}
    for name in ("admin", "frontend"):
        path = tmp_path / name
        repo.git("clone", "--no-local", str(repo.path), str(path))
        other[name] = type(repo)(path)
    admin = other["admin"]
    b0 = admin.commit("B0", "admin")
    b1 = admin.commit("B1", "config")
    b2 = admin.commit("B2", "fixed")
    c0 = other["frontend"].commit("C0", "frontend")
    paths = {"api": repo.path, **{k: r.path for k, r in other.items()}}
    v1 = manifest("v1", "build", frontend=c0, api=api0, admin=b0)
    v2 = manifest("v2", frontend=c0, api=api1, admin=b0)
    v3 = manifest("v3", frontend=c0, api=api0, admin=b2)

    for base, verdict, api_state in (
        (v1, "FORWARD", "UNCHANGED"),
        (v2, "MIXED_ROLLBACK", "ROLLBACK"),
    ):
        result = compare_manifests(base, v3, paths)
        assert (
            result.base_release_id,
            result.base_manifest_type,
            result.target_release_id,
            result.target_manifest_type,
        ) == (base.release_id, base.manifest_type, "v3", "deploy")
        assert result.verdict == verdict and result.evidence_complete
        admin_diff, api_diff, front_diff = result.components
        assert [c.name for c in result.components] == ["admin", "api", "frontend"]
        assert (admin_diff.state, api_diff.state, front_diff.state) == (
            "FORWARD",
            api_state,
            "UNCHANGED",
        )
        assert admin_diff.entered == (git.Commit(b1, "B1"), git.Commit(b2, "B2"))
        assert front_diff.diff_stat is None
        if api_state == "ROLLBACK":
            assert api_diff.exited == (git.Commit(api1, "A1"),)
            assert api_diff.diff_stat == "1 file changed, 1 deletion(-)"


@pytest.mark.parametrize(
    "states,expected",
    [
        (["UNCHANGED"], "IDENTICAL"),
        (["ADDED", "REMOVED"], "FORWARD"),
        (["ROLLBACK", "ROLLBACK"], "CLEAN_ROLLBACK"),
        (["ROLLBACK", "UNCHANGED"], "CLEAN_ROLLBACK"),
        *[
            (["ROLLBACK", s], "MIXED_ROLLBACK")
            for s in ("FORWARD", "DIVERGED", "ADDED", "REMOVED")
        ],
        (["FORWARD", "DIVERGED"], "DIVERGED"),
        (["ROLLBACK", "DIVERGED", "INDETERMINATE"], "INDETERMINATE"),
    ],
)
def test_verdict(states, expected):
    assert _verdict(set(states)) == expected


def test_composition():
    sha = "1" * 40
    result = compare_manifests(
        manifest(old=sha, same=sha), manifest(new=sha, same=sha), {}
    )
    assert result.evidence_complete and result.verdict == "FORWARD"
    assert [(c.base_sha, c.target_sha, c.state) for c in result.components] == [
        (None, sha, "ADDED"),
        (sha, None, "REMOVED"),
        (sha, sha, "UNCHANGED"),
    ]
    assert all(c.diff_stat is None for c in result.components)


def test_missing_and_unrelated(repo, tmp_path):
    a = repo.commit("start", "1")
    missing = "f" * 40
    assert single(tmp_path, a, missing).reason == "REPO_UNAVAILABLE"
    c = single(repo.path, a, missing)
    assert (c.reason, c.missing_shas) == ("COMMIT_NOT_FOUND", (missing,))
    assert single(repo.path, a, repo.node("orphan")).reason == "UNRELATED_HISTORIES"
    b = repo.commit("end", "2")
    c = single(repo.shallow_clone(1), a, b)
    assert (c.reason, c.missing_shas) == ("SHALLOW_MISSING_COMMIT", (a,))


def test_git_error_isolated(repo, tmp_path):
    a = repo.commit("one", "1")
    b = repo.commit("two", "2")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").write_text("invalid gitfile", encoding="ascii")
    result = compare_manifests(
        manifest(bad=a, good=a),
        manifest(bad=b, good=b),
        {"bad": broken, "good": repo.path},
    )
    bad, good = result.components
    assert result.verdict == "INDETERMINATE" and not result.evidence_complete
    assert bad.reason == "GIT_ERROR" and bad.error
    assert good.state == "FORWARD" and good.entered == (git.Commit(b, "two"),)


def test_criss_cross(repo):
    root = repo.commit("root", "1")
    a, b = repo.node("a", root), repo.node("b", root)
    left, right = repo.node("L", a, b), repo.node("R", b, a)
    c = single(repo.path, left, right)
    assert c.state == "DIVERGED" and c.diff_stat == ""
    assert c.merge_bases == tuple(sorted((a, b)))
    assert c.entered == (git.Commit(right, "R"),)
    assert c.exited == (git.Commit(left, "L"),)


def test_hidden_path(partial_ancestry):
    full, shallow, a, b, common = partial_ancestry
    assert single(full, a, b).state == "FORWARD"
    assert git.merge_bases(shallow, a, b) == (common,)
    assert not git.history_complete(shallow, a, b)
    assert single(shallow, a, b).reason == "SHALLOW_INCOMPLETE_HISTORY"


def test_shallow_linear(repo):
    repo.commit("older", "0")
    a = repo.commit("base", "1")
    b = repo.commit("target", "2")
    clone = repo.shallow_clone(2)
    assert git.history_complete(clone, a, b)
    c = single(clone, a, b)
    assert c.state == "FORWARD" and c.entered == (git.Commit(b, "target"),)


def test_visible_ancestry_with_hidden_side_branch(repo):
    a = repo.commit("base", "base")
    side = repo.node("hidden", a)
    side_tip = repo.node("side tip", side)
    b = repo.node("merge", a, side_tip)
    repo.git("update-ref", "refs/heads/main", b)
    clone = repo.shallow_clone(2)
    assert git.is_ancestor(clone, a, b)
    assert not git.has_commit(clone, side)
    c = single(clone, a, b)
    assert c.reason == "SHALLOW_INCOMPLETE_HISTORY" and c.entered == ()


def test_shared_boundary_can_hide_alternate_path(repo):
    old = repo.commit("old", "file")
    boundary = repo.node("boundary", old)
    middle = repo.node("middle", boundary)
    tip = repo.node("merge redundant parent", middle, old)
    repo.git("update-ref", "refs/heads/main", tip)
    clone = repo.shallow_clone(3)
    assert git.is_ancestor(clone, boundary, tip)
    assert git.Commit(old, "old") in git.exclusive_commits(clone, boundary, tip)
    assert git.Commit(old, "old") not in git.exclusive_commits(repo.path, boundary, tip)
    assert single(clone, boundary, tip).reason == "SHALLOW_INCOMPLETE_HISTORY"


def test_shallow_cut_between_common_ancestors(repo, tmp_path, capsys):
    a = repo.commit("A", "base\n")
    h1 = repo.node("H1", a)
    b = repo.node("B", h1)
    m1 = repo.node("M1", a, b)
    m2 = repo.node("M2", a, b)
    repo.git("branch", "tip-m1", m1)
    repo.git("update-ref", "refs/heads/main", m2)

    clone = tmp_path / "shallow-cut"
    repo.git(
        "clone",
        "--no-single-branch",
        "--depth",
        "2",
        repo.path.as_uri(),
        str(clone),
    )
    assert git.has_commit(clone, m1) and git.has_commit(clone, m2)
    assert git.has_commit(clone, a) and git.has_commit(clone, b)
    assert not git.has_commit(clone, h1)
    assert not git.is_ancestor(clone, a, b)

    oracle_bases = set(repo.git("merge-base", "--all", m1, m2).splitlines())
    assert oracle_bases == {b}

    full_comp = single(repo.path, m1, m2)
    assert full_comp.state == "DIVERGED"
    assert set(full_comp.merge_bases) == oracle_bases
    assert full_comp.entered == (git.Commit(m2, "M2"),)
    assert full_comp.exited == (git.Commit(m1, "M1"),)

    base_file = tmp_path / "base.json"
    target_file = tmp_path / "target.json"
    for path, release_id, cut_sha, ok_sha in (
        (base_file, "r1", m1, a),
        (target_file, "r2", m2, b),
    ):
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "release_id": release_id,
                    "manifest_type": "deploy",
                    "created_at": "2026-01-01T00:00:00Z",
                    "components": {
                        "cut": {"commit": cut_sha},
                        "ok": {"commit": ok_sha},
                    },
                }
            ),
            encoding="utf-8",
        )

    code = cli_main(
        [
            "compare",
            str(base_file),
            str(target_file),
            "--repo",
            f"cut={clone}",
            "--repo",
            f"ok={repo.path}",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    cut_report, ok_report = report["components"]
    assert captured.err == ""
    assert (code, report["evidence_complete"], cut_report["merge_bases"]) == (
        2,
        False,
        [],
    )
    assert report["verdict"] == "INDETERMINATE"
    assert (cut_report["state"], cut_report["reason"]) == (
        "INDETERMINATE",
        "SHALLOW_INCOMPLETE_HISTORY",
    )
    assert ok_report["state"] == "FORWARD"
    assert [c["sha"] for c in ok_report["entered"]] == [h1, b]
