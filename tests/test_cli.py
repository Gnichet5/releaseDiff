import json
import os
import shutil
import subprocess
import sysconfig

import pytest

from releasediff.engine import ComparisonResult, ComponentResult
from releasediff.git_ops import Commit
from releasediff.renderers import render_json, render_markdown, render_terminal


def run_cli(folder, *args):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe, 'Instale o projeto com pip install -e ".[dev]"'
    return subprocess.run([exe, *args], cwd=folder, capture_output=True, check=False)


def write_manifest(path, kind, **components):
    data = {
        "schema_version": 1,
        "release_id": path.stem,
        "manifest_type": kind,
        "created_at": "2026-12-08T10:00:00Z",
        "components": [{"name": name, "sha": sha} for name, sha in components.items()],
    }
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture
def releases(repo, tmp_path):
    paths = tmp_path / "repos"
    paths.mkdir()
    a0 = repo.commit("A0 base", "api")
    a1 = repo.commit("A1 ativa o novo fluxo de login", "api v2")
    # Only the API checkout requires an override.
    repo.git("clone", str(repo.path), str(tmp_path / "srv api"))
    for name in ("admin", "frontend"):
        repo.git("init", "--template=", "-b", "main", str(paths / name))
    admin = type(repo)(paths / "admin")
    b0 = admin.commit("B0 base", "admin")
    b1 = admin.commit("B1 corrige a validação", "admin 1")
    b2 = admin.commit("B2 ajusta `perfil` | edição", "admin 2")
    c0 = type(repo)(paths / "frontend").commit("C0 base", "frontend")
    for version, kind, api, adm in (
        ("v1", "build", a0, b0),
        ("v2", "deploy", a1, b0),
        ("v3", "deploy", a0, b2),
    ):
        write_manifest(
            tmp_path / f"{version}.json", kind, api=api, admin=adm, frontend=c0
        )
    return tmp_path, (a1, b1, b2)


@pytest.mark.parametrize("base,verdict", [("v2", "MIXED_ROLLBACK"), ("v1", "FORWARD")])
def test_acceptance(releases, base, verdict):
    folder, (a1, b1, b2) = releases
    args = (
        "compare",
        base + ".json",
        "v3.json",
        "--repo",
        "api=./srv api",
        "--format",
        "json",
    )
    proc = run_cli(folder, *args)
    assert proc.returncode == 0 and proc.stderr == b""
    data = json.loads(proc.stdout)
    assert data["verdict"] == verdict and data["evidence_complete"]
    admin, api, front = data["components"]
    assert [c["sha"] for c in admin["entered"]] == [b1, b2]
    assert front["state"] == "UNCHANGED" and front["diff_stat"] is None
    if base == "v2":
        assert [c["sha"] for c in api["exited"]] == [a1]
    else:
        assert api["state"] == "UNCHANGED"
    for filename in (base + ".json", "v3.json"):
        path = folder / filename
        src = json.loads(path.read_text())
        path.write_text(
            json.dumps(dict(reversed(src.items())), sort_keys=True), encoding="utf8"
        )
    assert run_cli(folder, *args).stdout == proc.stdout


def test_partial(releases):
    folder, _ = releases
    proc = run_cli(folder, "compare", "v2.json", "v3.json")
    output = proc.stdout.decode()
    assert proc.returncode == 2 and not proc.stderr
    assert "REPO_UNAVAILABLE" in output and "admin — avançou" in output
    assert "B1 corrige" in output and "frontend — sem alteração" in output


def test_identical_without_checkout(tmp_path):
    write_manifest(tmp_path / "v.json", "build", api="a" * 40)
    proc = run_cli(tmp_path, "compare", "v.json", "v.json")
    assert proc.returncode == 0 and b"IDENTICAL" in proc.stdout and not proc.stderr


@pytest.mark.parametrize(
    "args,expected",
    [
        ([], b"erro"),
        (["compare", "base"], b"erro"),
        (["compare", "a", "b", "--repo", "=x"], b"nome=caminho"),
        (["compare", "a", "b", "--repo", "api="], b"nome=caminho"),
        (["compare", "a", "b", "--format", "xml"], b"erro"),
        (["compare", "ausente", "b"], b"ausente"),
        (["compare", "malformado", "b"], b"malformado"),
        (["compare", "invalido", "b"], b"schema_version"),
    ],
)
def test_cli_errors(tmp_path, args, expected):
    (tmp_path / "malformado").write_text("{")
    (tmp_path / "invalido").write_text("{}")
    proc = run_cli(tmp_path, *args)
    assert proc.returncode == 1 and not proc.stdout and expected in proc.stderr


def test_help(tmp_path):
    proc = run_cli(tmp_path, "compare", "--help")
    assert proc.returncode == 0 and not proc.stderr and b"--repos-dir" in proc.stdout


def test_renderers():
    root, tip = "1" * 40, "2" * 40
    r = ComparisonResult(
        "origem",
        "build",
        "destino",
        "deploy",
        "FORWARD",
        True,
        (
            ComponentResult(
                "serviço|`a`",
                root,
                tip,
                "FORWARD",
                entered=(Commit(tip, "ação | `teste`"),),
                diff_stat="",
            ),
            ComponentResult("web", root, root, "UNCHANGED"),
        ),
    )
    md = render_markdown(r)
    assert "serviço&#124;&#96;a&#96;" in md and "ação &#124; &#96;teste&#96;" in md
    for output in (md, render_terminal(r)):
        assert "conteúdo do pacote" in output and "implantação registrada" in output
        assert "Entrou " + tip[:12] in output
    data = json.loads(render_json(r))
    assert [c["diff_stat"] for c in data["components"]] == ["", None]
    assert data["components"][0]["entered"][0]["sha"] == tip


def test_redirected_utf8_under_cp1252(tmp_path):
    exe = shutil.which("releasediff", path=sysconfig.get_path("scripts"))
    assert exe
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}

    help_proc = subprocess.run(
        [exe, "compare", "--help"], cwd=tmp_path, env=env, capture_output=True, check=False
    )
    assert help_proc.returncode == 0 and help_proc.stderr == b""
    assert "diretório" in help_proc.stdout.decode("utf-8")

    err_proc = subprocess.run(
        [exe, "compare", "a.json", "b.json", "--migration-dir", ""],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
    )
    assert err_proc.returncode == 1 and err_proc.stdout == b""
    assert "válido" in err_proc.stderr.decode("utf-8")
