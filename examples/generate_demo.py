"""Generate the offline ReleaseDiff example with real, deterministic Git histories."""

import argparse
import json
import os
import subprocess
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from releasediff.engine import compare_manifests
from releasediff.git_ops import is_checkout_root
from releasediff.manifest import load_manifest
from releasediff.renderers import render_json

HISTORY = {
    "api": [
        (
            "feat(checkout): create orders from cart",
            """def checkout(cart, session):
    return cart.create_order()
""",
        ),
        (
            "feat(auth): require session validation during checkout",
            """def checkout(cart, session):
    if not session.is_valid():
        raise PermissionError("Session expired")
    return cart.create_order()
""",
        ),
    ],
    "admin": [
        (
            "feat(orders): display order details",
            """def order_details(order):
    return {"id": order.id, "total": order.total}
""",
        ),
        (
            "feat(orders): add payment status to order details",
            """def order_details(order):
    return {
        "id": order.id,
        "total": order.total,
        "payment": order.payment.status,
    }
""",
        ),
        (
            "fix(orders): handle pending payment status",
            """def order_details(order):
    status = order.payment.status if order.payment else "pending"
    return {
        "id": order.id,
        "total": order.total,
        "payment": status,
    }
""",
        ),
    ],
    "frontend": [
        (
            "feat(cart): show checkout total",
            """def checkout_label(cart):
    return f"Finalizar pedido · R$ {cart.total:.2f}"
""",
        ),
    ],
}
VERSIONS = {"v1": (0, 0, 0), "v2": (1, 0, 0), "v3": (0, 2, 0)}

MIGRATION_FILE = "database/migrations/2026_12_10_add_payment_status.php"
MIGRATION_PHP = """<?php
return new class {
    public function up(): string {
        return "ALTER TABLE orders ADD COLUMN payment_status VARCHAR(20) NOT NULL DEFAULT 'pending';";
    }
};
"""
MIGRATION_VERSIONS = {"a": (0, 0), "b": (1, 0), "c": (2, 0)}


def git(path: Path, *args: str, day: int = 1) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ATTR_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
    )
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "ReleaseDiff Demo"
        env[f"GIT_{role}_EMAIL"] = "demo@example.invalid"
        env[f"GIT_{role}_DATE"] = f"2026-06-{day:02d}T12:00:00Z"
    return subprocess.run(
        ["git", *args],
        cwd=path,
        env=env,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()


def make_repo(path: Path, name: str) -> list[str]:
    path.mkdir()
    git(path, "init", "--template=", "--object-format=sha1", "-b", "main")
    file = path / f"{name}.py"
    commits = []
    for day, (message, code) in enumerate(HISTORY[name], 1):
        file.write_bytes(code.encode())
        git(path, "add", file.name)
        git(path, "commit", "-m", message, day=day)
        commits.append(git(path, "rev-parse", "HEAD"))
    return commits


def make_migration_repo(path: Path, name: str) -> list[str]:
    path.mkdir()
    git(path, "init", "--template=", "--object-format=sha1", "-b", "main")
    if name == "frontend":
        file = path / "frontend.py"
        message, code = HISTORY["frontend"][0]
        file.write_bytes(code.encode())
        git(path, "add", file.name)
        git(path, "commit", "-m", message, day=10)
        return [git(path, "rev-parse", "HEAD")]

    app = path / "api.py"
    app.write_bytes(
        b'def record_payment(order_id, amount):\n    return {"order_id": order_id, "amount": amount}\n'
    )
    git(path, "add", app.name)
    git(path, "commit", "-m", "feat(payments): record order payment", day=10)
    rev_a = git(path, "rev-parse", "HEAD")

    mig = path / MIGRATION_FILE
    mig.parent.mkdir(parents=True, exist_ok=True)
    mig.write_bytes(MIGRATION_PHP.encode())
    git(path, "add", MIGRATION_FILE)
    git(path, "commit", "-m", "feat(db): add payment_status column migration", day=11)
    rev_b = git(path, "rev-parse", "HEAD")

    git(path, "rm", MIGRATION_FILE)
    git(
        path,
        "commit",
        "-m",
        "chore(db): prune applied migration file after baseline refresh",
        day=12,
    )
    rev_c = git(path, "rev-parse", "HEAD")
    return [rev_a, rev_b, rev_c]


def save(path: Path, text: str) -> None:
    data = text.encode()
    if path.exists():
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            raise FileExistsError(
                f"Arquivo diferente em {path}. Escolha outro destino."
            )
        return
    with path.open("xb") as stream:
        stream.write(data)


def html(reports: dict[str, dict], migration_reports: dict[str, dict]) -> str:
    template = Path(__file__).with_name("demo.html").read_text(encoding="utf-8")
    payload = json.dumps(reports, sort_keys=True).replace("<", "\\u003c")
    mig_payload = json.dumps(migration_reports, sort_keys=True).replace("<", "\\u003c")
    return template.replace("<!--REPORTS-->", payload).replace(
        "<!--MIGRATION_REPORTS-->", mig_payload
    )


def _stage_scenario(
    scenario_root: Path,
    components: tuple[str, ...],
    builder,
    versions: dict[str, tuple[int, ...]],
    start_day: int,
) -> dict[str, dict]:
    repos = scenario_root / "repos"
    reports_dir = scenario_root / "reports"
    for folder in (scenario_root, repos, reports_dir):
        folder.mkdir(parents=True, exist_ok=True)
        if folder.resolve() != folder:
            raise FileExistsError(f"Diretório redirecionado: {folder}")
    checkouts = {name: repos / name for name in components}
    revisions = {}
    with TemporaryDirectory(dir=scenario_root) as temp:
        for name, checkout in checkouts.items():
            staged = Path(temp) / name
            revisions[name] = builder(staged, name)
            if checkout.exists():
                if (
                    checkout.resolve() != checkout
                    or not is_checkout_root(checkout)
                    or git(checkout, "rev-parse", "HEAD") != revisions[name][-1]
                ):
                    raise FileExistsError(f"Checkout incompatível: {checkout}")
            else:
                staged.rename(checkout)

    manifests = {}
    for offset, (version, indexes) in enumerate(versions.items()):
        day = start_day + offset
        data = {
            "schema_version": 1,
            "release_id": version,
            "manifest_type": "deploy",
            "created_at": f"2026-06-{day:02d}T18:00:00Z",
            "components": [
                {"name": name, "sha": revisions[name][index]}
                for name, index in zip(components, indexes, strict=True)
            ],
        }
        path = scenario_root / f"{version}.json"
        save(path, json.dumps(data, indent=2) + "\n")
        manifests[version] = load_manifest(path)

    reports = {}
    for base, target in product(manifests, repeat=2):
        key = f"{base}-{target}"
        comparison = compare_manifests(manifests[base], manifests[target], checkouts)
        if not comparison.evidence_complete:
            raise RuntimeError(f"Evidência incompleta para {key}")
        report = render_json(comparison)
        save(reports_dir / f"{key}.json", report + "\n")
        reports[key] = json.loads(report)
    return reports


def generate(output: Path) -> None:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if output.resolve() != output:
        raise FileExistsError(f"Diretório redirecionado: {output}")
    reports = _stage_scenario(
        output, tuple(HISTORY), make_repo, VERSIONS, start_day=1
    )
    migration_reports = _stage_scenario(
        output / "migration",
        ("api", "frontend"),
        make_migration_repo,
        MIGRATION_VERSIONS,
        start_day=10,
    )
    save(output / "index.html", html(reports, migration_reports))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        generate(args.output)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Erro ao gerar a demonstração: {exc}\n")
    print((args.output / "index.html").resolve())
