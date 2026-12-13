"""Interface de linha de comando do ReleaseDiff."""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from .engine import compare_manifests, normalize_migration_dir
from .manifest import ManifestError, load_manifest
from .renderers import render_json, render_markdown, render_terminal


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
    if (
        not sep
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or not path.strip()
    ):
        raise argparse.ArgumentTypeError("use --repo nome=caminho")
    return name, Path(path)


def _migration_dir(value: str) -> str:
    try:
        return normalize_migration_dir(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"use --migration-dir com caminho relativo válido ({exc})"
        ) from exc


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
    formats = {
        "terminal": render_terminal,
        "markdown": render_markdown,
        "json": render_json,
    }
    compare.add_argument(
        "--format", choices=formats, default="terminal", help="formato do relatório"
    )
    args = parser.parse_args(argv)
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
    return 0 if result.evidence_complete else 2
