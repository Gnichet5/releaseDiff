"""Interface de linha de comando do ReleaseDiff."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from .engine import (
    VALID_POLICY_RULES,
    PolicyViolation,
    compare_manifests,
    evaluate_policy_gates,
    normalize_migration_dir,
)
from .manifest import (
    COMPONENT_NAME_RE,
    ManifestError,
    dump_manifest,
    load_manifest,
    parse_manifest,
)
from .renderers import render_json, render_markdown, render_terminal
from .snapshot import SnapshotError, create_snapshot, discover_checkouts


def _emit(stream: TextIO, text: str) -> None:
    # Redirected streams (including Windows cp1252 pipes and GitHub summaries) emit UTF-8.
    if not stream.isatty() and hasattr(stream, "buffer"):
        stream.buffer.write(text.encode("utf-8", errors="backslashreplace"))
        stream.buffer.flush()
    else:
        stream.write(text)
        stream.flush()


class Parser(argparse.ArgumentParser):
    def _print_message(self, message: str, file: TextIO | None = None) -> None:
        if message:
            _emit(sys.stderr if file is None else file, message)

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: erro: {message}\n")


def _repo(value: str) -> tuple[str, Path]:
    name, sep, path = value.partition("=")
    if not sep or not COMPONENT_NAME_RE.fullmatch(name) or not path.strip():
        raise argparse.ArgumentTypeError("use --repo nome=caminho")
    return name, Path(path)


def _migration_dir(value: str) -> str:
    try:
        return normalize_migration_dir(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"use --migration-dir com caminho relativo válido ({exc})"
        ) from exc


def _format_policy_violations(violations: Sequence[PolicyViolation]) -> str:
    details = []
    for violation in violations:
        if violation.components:
            details.append(f"{violation.rule} ({', '.join(violation.components)})")
        else:
            details.append(violation.rule)
    return "Política violada (--fail-on): " + "; ".join(details) + "."


def _run_compare(args: argparse.Namespace) -> int:
    formats = {
        "terminal": render_terminal,
        "markdown": render_markdown,
        "json": render_json,
    }
    try:
        base = load_manifest(args.base)
        target = load_manifest(args.alvo)
    except ManifestError as exc:
        _emit(sys.stderr, f"Erro ao ler manifesto: {exc}\n")
        return 1

    checkouts = {
        c.name: args.repos_dir / c.name for m in (base, target) for c in m.components
    }
    checkouts.update(args.repo)
    result = compare_manifests(
        base, target, checkouts, migration_dirs=args.migration_dir
    )
    report = formats[args.format](result)
    _emit(sys.stdout, report + "\n")

    if args.summary_file is not None or args.github_summary:
        md_payload = (
            report if args.format == "markdown" else render_markdown(result)
        ) + "\n"
        if args.summary_file is not None:
            try:
                args.summary_file.parent.mkdir(parents=True, exist_ok=True)
                args.summary_file.write_text(
                    md_payload, encoding="utf-8", newline="\n"
                )
            except OSError as exc:
                _emit(
                    sys.stderr,
                    f"Erro ao gravar resumo em {args.summary_file}: {exc}\n",
                )
                return 1
        if args.github_summary:
            gh_summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
            if not gh_summary:
                _emit(
                    sys.stderr,
                    "Aviso: GITHUB_STEP_SUMMARY não está definido; "
                    "resumo do GitHub Actions ignorado.\n",
                )
            else:
                try:
                    gh_path = Path(gh_summary)
                    gh_path.parent.mkdir(parents=True, exist_ok=True)
                    with gh_path.open("a", encoding="utf-8", newline="\n") as stream:
                        stream.write(md_payload)
                except OSError as exc:
                    _emit(
                        sys.stderr,
                        f"Erro ao gravar resumo do GitHub Actions em {gh_summary}: {exc}\n",
                    )
                    return 1

    if not result.evidence_complete:
        return 2

    violations = evaluate_policy_gates(result, args.fail_on)
    if violations:
        _emit(sys.stderr, _format_policy_violations(violations) + "\n")
        return 3
    return 0


def _run_snapshot(args: argparse.Namespace) -> int:
    try:
        checkouts = discover_checkouts(args.repos_dir, args.repo)
        manifest = create_snapshot(
            args.release_id,
            checkouts,
            manifest_type=args.manifest_type,
            created_at=args.created_at,
            with_remote=args.with_remote,
        )
        rendered = dump_manifest(manifest) + "\n"
        parse_manifest(json.loads(rendered), source="<snapshot>")
    except (SnapshotError, ManifestError) as exc:
        _emit(sys.stderr, f"Erro ao gerar snapshot: {exc}\n")
        return 1

    if args.out is not None:
        try:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8", newline="\n")
            load_manifest(args.out)
        except (OSError, ManifestError) as exc:
            _emit(sys.stderr, f"Erro ao gravar snapshot em {args.out}: {exc}\n")
            return 1
    else:
        _emit(sys.stdout, rendered)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = Parser(
        prog="releasediff", description="Compare o conteúdo de duas releases."
    )
    commands = parser.add_subparsers(dest="comando", required=True)

    compare = commands.add_parser("compare", help="comparar dois manifestos")
    compare.add_argument("base", type=Path, help="manifesto de origem")
    compare.add_argument("alvo", type=Path, help="manifesto de destino")
    compare.add_argument(
        "--repos-dir",
        type=Path,
        default=Path("repos"),
        help="diretório dos checkouts (padrão: ./repos)",
    )
    compare.add_argument(
        "--repo",
        type=_repo,
        action="append",
        default=[],
        metavar="nome=caminho",
        help="substituir o checkout de um componente (repetível)",
    )
    compare.add_argument(
        "--migration-dir",
        type=_migration_dir,
        action="append",
        default=None,
        metavar="CAMINHO",
        help="diretório relativo de migrações a observar (repetível; substitui os padrões)",
    )
    compare.add_argument(
        "--format",
        choices=("terminal", "markdown", "json"),
        default="terminal",
        help="formato do relatório",
    )
    compare.add_argument(
        "--fail-on",
        choices=VALID_POLICY_RULES,
        action="append",
        default=[],
        help="falhar com código 3 quando a política for violada (repetível)",
    )
    compare.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        metavar="CAMINHO",
        help="gravar relatório Markdown em arquivo UTF-8",
    )
    compare.add_argument(
        "--github-summary",
        action="store_true",
        default=False,
        help="anexar relatório Markdown ao arquivo indicado por GITHUB_STEP_SUMMARY",
    )

    snapshot = commands.add_parser(
        "snapshot", help="gerar manifesto v1 a partir de checkouts Git locais"
    )
    snapshot.add_argument(
        "release_id", help="identificador da release (ex.: v2026.12.27)"
    )
    snapshot.add_argument(
        "--repos-dir",
        type=Path,
        default=None,
        help="diretório dos checkouts (padrão: ./repos)",
    )
    snapshot.add_argument(
        "--repo",
        type=_repo,
        action="append",
        default=[],
        metavar="nome=caminho",
        help="definir ou substituir o checkout de um componente (repetível)",
    )
    snapshot.add_argument(
        "--type",
        dest="manifest_type",
        choices=("deploy", "build"),
        default="deploy",
        help="tipo do manifesto (padrão: deploy)",
    )
    snapshot.add_argument(
        "--created-at",
        default=None,
        metavar="ISO8601",
        help="timestamp ISO 8601 com fuso horário (padrão: UTC atual)",
    )
    snapshot.add_argument(
        "--with-remote",
        action="store_true",
        default=False,
        help="incluir metadado repository normalizado a partir do remote origin",
    )
    snapshot.add_argument(
        "--out",
        type=Path,
        default=None,
        metavar="CAMINHO",
        help="gravar manifesto JSON em arquivo UTF-8 (padrão: stdout)",
    )

    args = parser.parse_args(argv)
    if args.comando == "compare":
        return _run_compare(args)
    if args.comando == "snapshot":
        return _run_snapshot(args)
    return 1
