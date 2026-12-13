import pytest

from releasediff import git_ops as ops


def test_checkout_roots(repo, tmp_path):
    nested = repo.path / "ordinary"
    nested.mkdir()
    assert ops.is_checkout_root(repo.path)
    assert not ops.is_checkout_root(nested)
    assert not ops.is_checkout_root(tmp_path / "absent")
    assert not ops.is_checkout_root(tmp_path)
    with pytest.raises(ops.GitError):
        ops.is_shallow(nested)
    repo.commit("initial", "base")
    linked = tmp_path / "linked checkout"
    repo.git("worktree", "add", "--detach", str(linked))
    assert ops.is_checkout_root(linked)


def test_linear(repo):
    root = repo.path
    a = repo.commit("base", "old\n")
    b = repo.commit("add café", "new\n")
    c = repo.commit("target", "new\nextra\n")
    assert not ops.is_shallow(root)
    assert ops.has_commit(root, c.upper())
    assert ops.is_ancestor(root, a, c)
    assert not ops.is_ancestor(root, c, a)
    assert ops.merge_bases(root, c, a) == (a,)
    assert ops.exclusive_commits(root, a, c) == (
        ops.Commit(b, "add café"),
        ops.Commit(c, "target"),
    )
    assert ops.exclusive_commits(root, c, a) == ()
    assert ops.diff_stat(root, a, c) == "1 file changed, 2 insertions(+), 1 deletion(-)"
    assert ops.diff_stat(root, c, a) == "1 file changed, 1 insertion(+), 2 deletions(-)"
    assert ops.diff_stat(root, c, repo.node("same tree", c)) == ""


def test_object_types_and_errors(repo):
    a = repo.commit("base", "old")
    missing = "f" * 40
    repo.git("tag", "-a", "v1", "-m", "annotated")
    for sha in (
        missing,
        repo.git("rev-parse", "HEAD:file.txt"),
        repo.git("rev-parse", "v1"),
    ):
        assert not ops.has_commit(repo.path, sha)
    with pytest.raises(ValueError):
        ops.has_commit(repo.path, "HEAD")
    for query in (
        ops.is_ancestor,
        ops.merge_bases,
        ops.exclusive_commits,
        ops.diff_stat,
    ):
        with pytest.raises(ops.GitError):
            query(repo.path, a, missing)


def test_divergence_and_criss_cross(repo):
    common = repo.commit("root", "content")
    left = repo.node("left", common)
    right = repo.node("right", common)
    repo.git("branch", "left", left)
    repo.git("branch", "right", right)
    assert ops.merge_bases(repo.path, left, right) == (common,)
    assert ops.exclusive_commits(repo.path, left, right) == (
        ops.Commit(right, "right"),
    )
    assert ops.exclusive_commits(repo.path, right, left) == (ops.Commit(left, "left"),)
    m1 = repo.node("left merge", left, right)
    m2 = repo.node("right merge", right, left)
    assert ops.merge_bases(repo.path, m1, m2) == tuple(sorted((left, right)))


def test_unrelated(repo):
    a = repo.commit("first root", "file")
    b = repo.node("second root")
    assert not ops.is_shallow(repo.path)
    assert not ops.is_ancestor(repo.path, a, b)
    assert ops.merge_bases(repo.path, a, b) == ()


def test_shallow_missing_commit(repo):
    a = repo.commit("base", "1")
    b = repo.commit("target", "2")
    clone = repo.shallow_clone(1)
    assert ops.is_shallow(clone)
    assert ops.has_commit(clone, b)
    assert not ops.has_commit(clone, a)


def test_shallow_hidden_common_base(repo):
    common = repo.commit("base", "1")
    left = repo.commit("left", "2")
    right = repo.node("right", common)
    repo.git("branch", "right", right)
    clone = repo.shallow_clone(1)
    assert ops.is_shallow(clone)
    assert ops.has_commit(clone, left) and ops.has_commit(clone, right)
    assert not ops.has_commit(clone, common)
    assert ops.merge_bases(repo.path, left, right) == (common,)
    assert ops.merge_bases(clone, left, right) == ()


def test_shallow_hidden_ancestry_with_visible_base(partial_ancestry):
    full, shallow, a, b, common = partial_ancestry
    assert ops.is_ancestor(full, a, b)
    assert ops.merge_bases(full, a, b) == (a,)
    assert ops.is_shallow(shallow)
    assert ops.has_commit(shallow, a) and ops.has_commit(shallow, b)
    assert not ops.is_ancestor(shallow, a, b)
    assert ops.merge_bases(shallow, a, b) == (common,)


def test_commit_changed_paths_objects_and_root(repo):
    root = repo.commit("initial", "hello\n")
    assert ops.commit_changed_paths(repo.path, root) == ("file.txt",)
    second = repo.commit("edit", "world\n")
    assert ops.commit_changed_paths(repo.path, second) == ("file.txt",)

    repo.git("tag", "-a", "v1-tag", "-m", "annotated")
    for non_commit in (
        "f" * 40,
        repo.git("rev-parse", "HEAD:file.txt"),
        repo.git("rev-parse", "v1-tag"),
    ):
        with pytest.raises(ops.GitError):
            ops.commit_changed_paths(repo.path, non_commit)
    with pytest.raises(ValueError):
        ops.commit_changed_paths(repo.path, "HEAD")
