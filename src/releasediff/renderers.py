"""Portuguese reports derived only from the comparison result."""

import json
import re
import unicodedata
from dataclasses import asdict

from .engine import ComparisonResult, ComponentResult

_STATES = {
    "ADDED": "adicionado",
    "REMOVED": "removido",
    "UNCHANGED": "sem alteração",
    "FORWARD": "avançou",
    "ROLLBACK": "voltou",
    "DIVERGED": "históricos divergentes",
    "INDETERMINATE": "indeterminado",
}
_VERDICTS = {
    "IDENTICAL": "mesma composição",
    "FORWARD": "atualização da composição",
    "CLEAN_ROLLBACK": "reversão dos componentes alterados",
    "MIXED_ROLLBACK": "reversão combinada com outras mudanças",
    "DIVERGED": "há históricos divergentes",
    "INDETERMINATE": "faltam evidências para concluir",
}
_REASONS = {
    "REPO_UNAVAILABLE": "checkout indisponível",
    "COMMIT_NOT_FOUND": "commit ausente",
    "SHALLOW_MISSING_COMMIT": "commit ausente no clone raso",
    "SHALLOW_INCOMPLETE_HISTORY": "histórico incompleto no clone raso",
    "UNRELATED_HISTORIES": "históricos sem ancestral comum",
    "GIT_ERROR": "falha ao consultar o Git",
}


def _release(identifier: str, kind: str) -> str:
    meaning = "conteúdo do pacote" if kind == "build" else "implantação registrada"
    return f"{identifier} ({kind}, {meaning})"


def _status(c: ComponentResult) -> str:
    status = f"{_STATES[c.state]} ({c.state})"
    if c.reason:
        status += f" — {_REASONS[c.reason]} ({c.reason})"
    if c.missing_shas:
        status += " — " + ", ".join(c.missing_shas)
    if c.error:
        status += f" — {c.error}"
    return status


def _heading(r: ComparisonResult) -> tuple[str, str]:
    releases = (
        f"{_release(r.base_release_id, r.base_manifest_type)} → "
        f"{_release(r.target_release_id, r.target_manifest_type)}"
    )
    if not r.evidence_complete:
        evidence = "incompleta"
    elif any(c.migration_risk.state == "INCOMPLETE" for c in r.components):
        evidence = "completa (apenas topologia; inspeção de migrações incompleta)"
    else:
        evidence = "completa"
    return releases, f"Veredito: {r.verdict} ({_VERDICTS[r.verdict]}) · Evidência: {evidence}"


def format_display_path(path: str) -> str:
    """Represent controls, raw bytes, and backslashes legibly and distinctly on one line."""
    out: list[str] = []
    for ch in path:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif 0xDC80 <= code <= 0xDCFF:
            out.append(f"\\x{code - 0xDC00:02x}")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        elif unicodedata.category(ch).startswith("C") or unicodedata.category(ch) in (
            "Zl",
            "Zp",
        ):
            if code <= 0xFFFF:
                out.append(f"\\u{code:04x}")
            else:
                out.append(f"\\U{code:08x}")
        else:
            out.append(ch)
    return "".join(out)


def _migration_lines(c: ComponentResult):
    risk = c.migration_risk
    if risk.findings:
        if c.state == "ROLLBACK":
            yield "Confira o schema do banco antes de concluir o rollback."
        else:
            yield "Confira o schema do banco: commits que saíram tocaram migrações."
        for finding in risk.findings:
            for path in finding.paths:
                yield f"Commit que saiu: {finding.sha[:12]} · {format_display_path(path)}"
    if risk.state == "INCOMPLETE":
        if risk.error:
            yield (
                "Inspeção de migrações incompleta (INCOMPLETE; "
                f"evidência completa refere-se apenas à topologia) — {risk.error}"
            )
        else:
            yield (
                "Inspeção de migrações incompleta (INCOMPLETE) — "
                "histórico do componente indeterminado."
            )


def _commits(c: ComponentResult):
    for label, commits in (("Entrou", c.entered), ("Saiu", c.exited)):
        for commit in commits:
            yield f"{label} {commit.sha[:12]} — {commit.subject}"


def _line(value: str) -> str:
    return " ".join(value.splitlines())


def render_terminal(result: ComparisonResult) -> str:
    releases, verdict = _heading(result)
    lines = [_line(releases), verdict, ""]
    for c in result.components:
        lines.append(f"{_line(c.name)} — {_line(_status(c))}")
        lines.extend(f"  {_line(note)}" for note in _migration_lines(c))
        lines.extend(f"  {_line(entry)}" for entry in _commits(c))
    return "\n".join(lines)


def _md(value: str) -> str:
    # Character references remain literal in GFM table cells and headings.
    return re.sub(r"[&<>|`*_~#\[\]\\!]", lambda m: f"&#{ord(m[0])};", _line(value))


def render_markdown(result: ComparisonResult) -> str:
    releases, verdict = _heading(result)
    lines = [
        f"## {_md(releases)}",
        "",
        verdict,
        "",
        "| Componente | Situação |",
        "| --- | --- |",
    ]
    for c in result.components:
        lines.append(f"| {_md(c.name)} | {_md(_status(c))} |")
    for c in result.components:
        notes = list(_migration_lines(c))
        if notes or c.entered or c.exited:
            lines.extend(("", f"### {_md(c.name)}", ""))
            lines.extend(f"- {_md(note)}" for note in notes)
            lines.extend(f"- {_md(entry)}" for entry in _commits(c))
    return "\n".join(lines)


def render_json(result: ComparisonResult) -> str:
    return json.dumps(asdict(result), indent=2, sort_keys=True)
