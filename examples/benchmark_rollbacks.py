"""Reproducible rollback benchmark using real Git repositories and the Python standard library."""

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import venv
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_COMMITS = (10, 100, 500, 1000)
MIG_DIRS = (
    "migrations",
    "database/migrations",
    "alembic/versions",
    "db/migrate",
)

COUNT_HELPER = """
import json
import subprocess
import sys

git_subprocesses = 0
real_run = subprocess.run

def counting_run(cmd, *args, **kwargs):
    global git_subprocesses
    if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).lower().endswith(("git", "git.exe")):
        git_subprocesses += 1
    return real_run(cmd, *args, **kwargs)

subprocess.run = counting_run

from releasediff.engine import compare_manifests
from releasediff.manifest import load_manifest
from releasediff.renderers import render_json

base = load_manifest(sys.argv[1])
target = load_manifest(sys.argv[2])
result = compare_manifests(base, target, {"api": sys.argv[3]})
print(json.dumps({"git_subprocesses": git_subprocesses, "report": json.loads(render_json(result))}, sort_keys=True))
"""


def clean_git_env() -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k != "PYTHONPATH" and not k.startswith("GIT_")
    }
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ATTR_NOSYSTEM="1",
    )
    return env


def build_wheel_from_source(source_dir: Path, wheel_dir: Path) -> Path:
    wheel_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "-q",
            "--no-deps",
            str(source_dir),
            "-w",
            str(wheel_dir),
        ],
        check=True,
    )
    wheels = list(wheel_dir.glob("releasediff-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected 1 wheel in {wheel_dir}, got {wheels}")
    return wheels[0]


def export_ref_source(repo_root: Path, ref: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "archive", "--format=tar", ref],
        cwd=repo_root,
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["tar", "-xf", "-"],
        cwd=dest,
        input=archive.stdout,
        capture_output=True,
        check=True,
    )
    return dest


def create_wheel_venv(venv_dir: Path, wheel: Path, env: dict[str, str]) -> tuple[Path, Path]:
    venv.EnvBuilder(with_pip=True).create(venv_dir)
    bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    py = bin_dir / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(
        [str(py), "-m", "pip", "install", "-q", "--no-deps", str(wheel)],
        env=env,
        check=True,
    )
    cli = Path(shutil.which("releasediff", path=str(bin_dir)) or "")
    if not cli.is_file():
        raise RuntimeError(f"Missing releasediff CLI in {bin_dir}")
    return py, cli


def prepare_repo(
    work_dir: Path, n_commits: int, env: dict[str, str]
) -> tuple[Path, Path, Path, float, int, str, str]:
    t0 = time.perf_counter()
    repo_dir = work_dir / f"repo_{n_commits}"
    repo_dir.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-q", "--template=", "--object-format=sha1", "-b", "main"],
        cwd=repo_dir,
        env=env,
        check=True,
    )

    chunks: list[bytes] = []
    base_ts = 1_750_000_000

    def emit_commit(
        mark: int, parent_mark: int | None, subject: str, files: dict[str, bytes]
    ) -> None:
        ts = base_ts + mark * 60
        subj_bytes = subject.encode()
        chunks.append(
            f"commit refs/heads/main\nmark :{mark}\n"
            f"author ReleaseDiff Bench <bench@example.invalid> {ts} +0000\n"
            f"committer ReleaseDiff Bench <bench@example.invalid> {ts} +0000\n"
            f"data {len(subj_bytes)}\n".encode()
            + subj_bytes
            + b"\n"
        )
        if parent_mark is not None:
            chunks.append(f"from :{parent_mark}\n".encode())
        for rel_path, content in files.items():
            chunks.append(
                f"M 100644 inline {rel_path}\ndata {len(content)}\n".encode()
                + content
                + b"\n"
            )
        chunks.append(b"\n")

    emit_commit(
        1,
        None,
        "chore: baseline release c0",
        {
            "src/app.py": b"VERSION = 0\n",
            "migrations_backup/000_legacy.sql": b"-- ignored backup dir\n",
        },
    )

    migration_commits = 0
    for i in range(1, n_commits + 1):
        mark = i + 1
        if i % 10 == 0:
            migration_commits += 1
            mig_dir = MIG_DIRS[(migration_commits - 1) % len(MIG_DIRS)]
            mig_file = f"{mig_dir}/{i:04d}_step.sql"
            emit_commit(
                mark,
                mark - 1,
                f"feat(db): migration commit {i}",
                {
                    mig_file: f"ALTER TABLE orders ADD COLUMN col_{i} INT;\n".encode(),
                    "src/app.py": f"VERSION = {i}\n".encode(),
                },
            )
        else:
            files = {f"src/module_{i % 5}.py": f"def step_{i}():\n    return {i}\n".encode()}
            if i % 25 == 0:
                files["migrations_backup/snapshot.sql"] = f"-- step {i}\n".encode()
            emit_commit(mark, mark - 1, f"feat(app): change {i}", files)

    chunks.append(b"done\n")
    subprocess.run(
        ["git", "fast-import", "--quiet", "--done"],
        cwd=repo_dir,
        env=env,
        input=b"".join(chunks),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "checkout", "-q", "-f", "main"],
        cwd=repo_dir,
        env=env,
        check=True,
    )
    revs = (
        subprocess.run(
            ["git", "rev-list", "--reverse", "main"],
            cwd=repo_dir,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        .stdout.strip()
        .splitlines()
    )
    c0, cn = revs[0], revs[-1]
    from_manifest = work_dir / f"from_{n_commits}.json"
    to_manifest = work_dir / f"to_{n_commits}.json"
    for path, rel_id, sha in ((from_manifest, f"r-{n_commits}", cn), (to_manifest, "r-0", c0)):
        payload = {
            "schema_version": 1,
            "release_id": rel_id,
            "manifest_type": "deploy",
            "created_at": "2026-12-12T00:00:00Z",
            "components": {"api": {"commit": sha}},
        }
        path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
    setup_seconds = time.perf_counter() - t0
    return repo_dir, from_manifest, to_manifest, setup_seconds, migration_commits, c0, cn


def benchmark_target(
    py: Path,
    cli: Path,
    from_m: Path,
    to_m: Path,
    repo_dir: Path,
    cwd: Path,
    env: dict[str, str],
    runs: int,
) -> tuple[list[float], int, dict]:
    # 1) Separate uninstrumented wall-clock runs of the public CLI
    raw_times: list[float] = []
    last_report: dict = {}
    cmd = [
        str(cli),
        "compare",
        str(from_m),
        str(to_m),
        "--repo",
        f"api={repo_dir}",
        "--format",
        "json",
    ]
    for _ in range(runs):
        t0 = time.perf_counter()
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        elapsed = time.perf_counter() - t0
        if proc.returncode != 0 or proc.stderr:
            raise RuntimeError(f"CLI failed ({proc.returncode}): {proc.stderr}")
        last_report = json.loads(proc.stdout)
        raw_times.append(round(elapsed, 4))

    # 2) Separate instrumented probe counting exact Git subprocess calls
    probe = subprocess.run(
        [str(py), "-c", COUNT_HELPER, str(from_m), str(to_m), str(repo_dir)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    probe_data = json.loads(probe.stdout)
    if probe_data["report"] != last_report:
        raise RuntimeError("Instrumented report differed from CLI report")
    return raw_times, int(probe_data["git_subprocesses"]), last_report


def run_benchmark(
    repo_root: Path,
    commits: Sequence[int],
    runs: int,
    baseline_ref: str | None,
    candidate_ref: str | None,
) -> dict:
    env = clean_git_env()
    py_ver = subprocess.run(
        [sys.executable, "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    git_ver = subprocess.run(
        ["git", "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        cand_src = (
            export_ref_source(repo_root, candidate_ref, work / "cand_src")
            if candidate_ref
            else repo_root
        )
        cand_wheel = build_wheel_from_source(cand_src, work / "cand_wheel")
        cand_py, cand_cli = create_wheel_venv(work / "cand_venv", cand_wheel, env)
        cand_label = candidate_ref or "HEAD"

        base_target: tuple[str, Path, Path] | None = None
        if baseline_ref:
            base_src = export_ref_source(repo_root, baseline_ref, work / "base_src")
            base_wheel = build_wheel_from_source(base_src, work / "base_wheel")
            base_py, base_cli = create_wheel_venv(work / "base_venv", base_wheel, env)
            base_target = (baseline_ref, base_py, base_cli)

        scenarios = []
        for n in commits:
            repo_dir, from_m, to_m, setup_s, mig_count, c0, cn = prepare_repo(work, n, env)
            cand_runs, cand_procs, cand_rep = benchmark_target(
                cand_py, cand_cli, from_m, to_m, repo_dir, work, env, runs
            )
            cand_comp = cand_rep["components"][0]
            if (
                cand_rep["verdict"] != "CLEAN_ROLLBACK"
                or len(cand_comp["exited"]) != n
                or len(cand_comp["migration_risk"]["findings"]) != mig_count
            ):
                raise RuntimeError(f"Unexpected candidate result for N={n}")

            entry: dict = {
                "exited_commits": n,
                "migration_commits": mig_count,
                "base_sha": cn,
                "target_sha": c0,
                "repo_setup_seconds": round(setup_s, 4),
                "candidate": {
                    "ref": cand_label,
                    "runs_seconds": cand_runs,
                    "median_seconds": round(statistics.median(cand_runs), 4),
                    "git_subprocesses": cand_procs,
                },
            }

            if base_target is not None:
                b_label, b_py, b_cli = base_target
                base_runs, base_procs, base_rep = benchmark_target(
                    b_py, b_cli, from_m, to_m, repo_dir, work, env, runs
                )
                base_comp = base_rep["components"][0]
                verdicts_equal = base_rep["verdict"] == cand_rep["verdict"]
                shas_equal = [x["sha"] for x in base_comp["exited"]] == [
                    x["sha"] for x in cand_comp["exited"]
                ]
                findings_equal = (
                    base_comp.get("migration_risk") == cand_comp.get("migration_risk")
                    if "migration_risk" in base_comp
                    else None
                )
                if not verdicts_equal or not shas_equal or findings_equal is False:
                    raise RuntimeError(f"Output mismatch between {b_label} and {cand_label} at N={n}")
                med_b = round(statistics.median(base_runs), 4)
                med_c = entry["candidate"]["median_seconds"]
                entry["baseline"] = {
                    "ref": b_label,
                    "runs_seconds": base_runs,
                    "median_seconds": med_b,
                    "git_subprocesses": base_procs,
                }
                entry["parity"] = {
                    "reports_identical": base_rep == cand_rep,
                    "verdicts_equal": verdicts_equal,
                    "exited_shas_equal": shas_equal,
                    "migration_findings_equal": findings_equal,
                }
                entry["speedup_factor"] = round(med_b / med_c, 2) if med_c > 0 else None
            scenarios.append(entry)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "environment": {
            "platform": platform.platform(),
            "python": py_ver,
            "git": git_ver,
            "runs_per_scenario": runs,
        },
        "scenarios": scenarios,
    }


def format_markdown(data: dict) -> str:
    env = data["environment"]
    lines = [
        "# ReleaseDiff Rollback Benchmark",
        "",
        f"- **Platform:** `{env['platform']}`",
        f"- **Python:** `{env['python']}`",
        f"- **Git:** `{env['git']}`",
        f"- **Runs per scenario:** `{env['runs_per_scenario']}` (setup excluded from comparison timings)",
        "",
    ]
    has_base = "baseline" in data["scenarios"][0]
    if has_base:
        b_ref = data["scenarios"][0]["baseline"]["ref"][:12]
        c_ref = data["scenarios"][0]["candidate"]["ref"][:12]
        lines.extend(
            [
                f"| Commits | Migrations | Setup (s) | `{b_ref}` runs (s) | `{b_ref}` median (s) | `{b_ref}` Git procs | `{c_ref}` runs (s) | `{c_ref}` median (s) | `{c_ref}` Git procs | Speedup | Parity |",
                "| ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: | ---: | :---: |",
            ]
        )
        for s in data["scenarios"]:
            b = s["baseline"]
            c = s["candidate"]
            p = s["parity"]
            parity_ok = "identical" if p["reports_identical"] else "verified"
            lines.append(
                f"| {s['exited_commits']} | {s['migration_commits']} | {s['repo_setup_seconds']:.4f} | "
                f"`{b['runs_seconds']}` | **{b['median_seconds']:.4f}** | `{b['git_subprocesses']}` | "
                f"`{c['runs_seconds']}` | **{c['median_seconds']:.4f}** | `{c['git_subprocesses']}` | "
                f"**{s['speedup_factor']}x** | {parity_ok} |"
            )
    else:
        c_ref = data["scenarios"][0]["candidate"]["ref"][:12]
        lines.extend(
            [
                f"| Commits | Migrations | Setup (s) | `{c_ref}` runs (s) | `{c_ref}` median (s) | `{c_ref}` Git procs |",
                "| ---: | ---: | ---: | --- | ---: | ---: |",
            ]
        )
        for s in data["scenarios"]:
            c = s["candidate"]
            lines.append(
                f"| {s['exited_commits']} | {s['migration_commits']} | {s['repo_setup_seconds']:.4f} | "
                f"`{c['runs_seconds']}` | **{c['median_seconds']:.4f}** | `{c['git_subprocesses']}` |"
            )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    parser.add_argument("--baseline-ref", type=str, default=None)
    parser.add_argument("--candidate-ref", type=str, default=None)
    parser.add_argument(
        "--commits", type=int, nargs="+", default=list(DEFAULT_COMMITS)
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--md-out", type=Path, default=None)
    args = parser.parse_args()

    result = run_benchmark(
        args.repo_root.resolve(),
        args.commits,
        args.runs,
        args.baseline_ref,
        args.candidate_ref,
    )
    md = format_markdown(result)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8", newline="\n")
    print(md, end="")
