# ReleaseDiff

Compare releases across multiple Git repositories. ReleaseDiff reads two manifests, checks commit ancestry in local repositories, reports which commits entered or left each component, and flags exited commits that touched database migration files.

**[Open the interactive live demo](https://gnichet5.github.io/releaseDiff/)** to explore all release comparisons in your browser—no local installation required.

## Did the fix restore the stable release?

An online store deploys v2. Customers report trouble checking out. The team rolls back the API in v3 while shipping two admin changes. A single repository log answers only part of the incident review.

| Question | Comparison | Result |
| --- | --- | --- |
| What changed during recovery? | v2 → v3 | **MIXED_ROLLBACK** · The API lost one commit and the admin gained two. |
| Did the team restore v1? | v1 → v3 | **FORWARD** · The API and storefront match v1. The admin is two commits ahead. |

The history identifies changes worth investigating. Confirming the cause requires operational evidence such as checkout traces or a reproduction.

![ReleaseDiff showing the API rollback and two admin commits](docs/desktop.png)

[View the mobile screenshot](docs/mobile.png)

## Quick start

Start in the root of a clean source checkout. Install Git and Python 3.11 or newer with pip and venv. The examples assume `python` starts that interpreter. Installing build tools may require network access. The Python package has zero runtime dependencies outside the standard library.

### PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe examples/generate_demo.py demo
.\.venv\Scripts\releasediff.exe compare demo/v2.json demo/v3.json --repos-dir demo/repos
.\.venv\Scripts\releasediff.exe compare demo/migration/c.json demo/migration/a.json --repos-dir demo/migration/repos
```

### Bash

```bash
python -m venv .venv
export PATH="$PWD/.venv/bin:$PWD/.venv/Scripts:$PATH"
python -m pip install .
python examples/generate_demo.py demo
releasediff compare demo/v2.json demo/v3.json --repos-dir demo/repos
releasediff compare demo/migration/c.json demo/migration/a.json --repos-dir demo/migration/repos
```

Open `demo/index.html` in a browser. A scenario banner at the top identifies which scenario is active and lets you switch between **Cenário 1 · Incidente no checkout (v0.1)** (`v1 → v2 → v3`, preserving the original v0.1 commits and SHAs) and **Cenário 2 · Rollback com migração (v0.2)** (`a → b → c`, demonstrating schema migration alerts even when endpoint trees match). The UI, terminal and Markdown reports are in Portuguese.

The generator creates deterministic SHA-1 repositories, deployment manifests and JSON reports under `demo/` and `demo/migration/`. If an existing output conflicts, choose a fresh directory.

## Installation and CLI

Run `python -m pip install .` in the checkout with your preferred environment active. For a wheel, run `python -m pip wheel --no-deps . -w dist`, then install the built wheel from `dist/releasediff-*.whl` (e.g. `python -m pip install dist/releasediff-0.3.0-py3-none-any.whl`). The wheel provides the CLI and library. The demo generator and template live in the source checkout.

With the environment active, run these examples **from the demo directory**.

```bash
releasediff compare v2.json v3.json
releasediff compare v1.json v3.json --format markdown
releasediff compare v2.json v3.json --repos-dir ./repos --repo api=./repos/api --format json
releasediff compare migration/c.json migration/a.json --repos-dir migration/repos
releasediff compare migration/c.json migration/a.json --repos-dir migration/repos --migration-dir database/migrations
```

By default the CLI resolves each component under `./repos/<name>` relative to the current working directory. Repeat `--repo` for individual overrides, quoting paths with spaces, e.g. `--repo "api=../service repos/api" --repo admin=../panel`. Each checkout must point to its worktree root. Added, removed and unchanged components need no checkout.

Repeat `--migration-dir PATH` to replace the default watched migration directories for that invocation with one or more repository-relative directories (e.g. `--migration-dir sql/migrations --migration-dir ops/ddl`).

### Generating manifests with `releasediff snapshot`

Capture a validated Manifest v1 directly from local Git checkouts (`HEAD^{commit}`):

```bash
releasediff snapshot v2026.12.27 --repos-dir ./repos --with-remote --out v2026.12.27.json
releasediff snapshot build-42 --type build --repo api=./srv-api --repo admin=./admin
```

- Scans immediate subdirectories containing `.git` inside `--repos-dir` (default `./repos` when present) and merges repeatable `--repo nome=caminho` overrides.
- Resolves each component's full 40-character lowercase SHA-1, validates component names and Manifest v1 schema round-trip, and writes deterministic UTF-8 LF JSON (to `--out PATH` or stdout).
- `--with-remote` inspects `git remote get-url origin` and normalizes HTTPS/SSH/Git remotes into `owner/repo` metadata, omitting local filesystem paths and `file://` URLs.
- `--created-at ISO8601` overrides the default UTC timestamp ending in `Z`.

### CI/CD policy gates and native summaries

Add repeatable `--fail-on {rollback,diverged,migration}` gates and native Markdown summaries to `releasediff compare`:

```bash
releasediff compare v2.json v3.json \
  --format json \
  --fail-on rollback \
  --fail-on migration \
  --summary-file reports/summary.md \
  --github-summary
```

- `--fail-on rollback`: triggers when any component is `ROLLBACK` (`CLEAN_ROLLBACK` or `MIXED_ROLLBACK`).
- `--fail-on diverged`: triggers when any component is `DIVERGED`.
- `--fail-on migration`: triggers when any component has non-empty `migration_risk.findings`.
- When a gate trips with complete Git evidence, the CLI exits with code `3` and writes a concise Portuguese summary to `stderr`, keeping `--format json` stdout 100% pure parseable JSON. Incomplete Git evidence keeps precedence with exit code `2`.
- `--summary-file PATH` writes the Markdown report (UTF-8 LF) regardless of `--format`. `--github-summary` appends Markdown directly to `$GITHUB_STEP_SUMMARY` (emitting a warning on `stderr` without crashing if unset).

## Rollback migration alerts

When a component is in `ROLLBACK` or `DIVERGED`, ReleaseDiff inspects every commit in `exited`—including intermediate commits when the base and target trees end up identical.

### Default directories and boundaries

By default, ReleaseDiff watches four repository-root-relative directories:

- `migrations/`
- `database/migrations/`
- `alembic/versions/`
- `db/migrate/`

Matching respects strict directory boundaries (`migrations_backup/` and a root file named `migrations` are distinct from `migrations/`). Passing `--migration-dir PATH` (repeatable) replaces these four defaults for that invocation. Additions, edits, deletions, and both source and destination paths of renames are checked—even if only one side of a rename falls inside an observed directory. Git path streams are read as raw bytes, split on NUL (`\0`) before reversible `surrogateescape` UTF-8 decoding, and inspected in bounded stdin batches (`git cat-file --batch` and `git diff-tree --stdin`) without normalizing `\r`, `\n`, `\r\n` or literal backslashes.

In JSON reports, path strings preserve exact decoded identity: non-UTF-8 raw bytes (such as `0xff`) are escaped by Python's JSON encoder as lone surrogates (e.g. `\udcff`), which round-trip losslessly in Python (`json.loads` + `.encode('utf-8', 'surrogateescape')`), though strict RFC 8259 parsers outside Python may reject or replace unpaired surrogates. In terminal and Markdown reports, control characters, Unicode line and paragraph separators (`U+2028`, `U+2029`), raw non-UTF-8 bytes and literal backslashes are rendered distinctly and reversibly on a single line (`\\`, `\r`, `\n`, `\t`, `\xHH`, `\uHHHH`, `\UHHHHHHHH`).

### First-parent rule for merges and root commits

Each `exited` commit is compared against its true first parent. Only a real root commit with zero parents in its commit object is compared against the empty tree; shallow-grafted boundaries are never mistaken for root commits.

For merge commits, comparing against the first parent reports the paths introduced into that mainline by the merge (while merged branch commits present in `exited` are each compared against their own first parent). When rolling back onto a first-parent mainline commit that already contained an earlier migration, this prevents false alarms from comparing the merge against a side-branch second parent.

### Exact command and real output (`c → a`)

In the generated `demo/migration` scenario, commit `b` adds `database/migrations/2026_12_10_add_payment_status.php` and commit `c` removes that file, leaving `c` with the exact same Git tree as `a`. Run from the checkout root:

```bash
python examples/generate_demo.py demo
releasediff compare demo/migration/c.json demo/migration/a.json --repos-dir demo/migration/repos
```

```text
c (deploy, implantação registrada) → a (deploy, implantação registrada)
Veredito: CLEAN_ROLLBACK (reversão dos componentes alterados) · Evidência: completa

api — voltou (ROLLBACK)
  Confira o schema do banco antes de concluir o rollback.
  Commit que saiu: 3108d0f406b1 · database/migrations/2026_12_10_add_payment_status.php
  Commit que saiu: b27a061f1128 · database/migrations/2026_12_10_add_payment_status.php
  Saiu 3108d0f406b1 — feat(db): add payment_status column migration
  Saiu b27a061f1128 — chore(db): prune applied migration file after baseline refresh
frontend — sem alteração (UNCHANGED)
```

### Performance

`examples/benchmark_rollbacks.py` benchmarks rollback comparisons across deterministic SHA-1 Git histories of 10, 100, 500 and 1,000 exited commits (`10%` touching watched migration directories), running three timed CLI comparisons per scenario with repository preparation excluded and verifying identical JSON reports.

Bounded batching (`COMMIT_BATCH_SIZE = 256` via `git cat-file --batch` and `git diff-tree --stdin`) replaced per-commit Git subprocess spawning:

| Exited commits | Migration commits | Git subprocesses (unbatched → v0.2.0) | Windows 11 median (unbatched → v0.2.0) | Linux container median (unbatched → v0.2.0) |
| ---: | ---: | :---: | :---: | :---: |
| 10 | 1 | `47 → 10` | `1.33s → 0.45s` (`2.96x`) | `0.19s → 0.12s` (`1.56x`) |
| 100 | 10 | `407 → 10` | `10.51s → 0.41s` (`25.92x`) | `0.97s → 0.13s` (`7.24x`) |
| 500 | 50 | `2,007 → 13` | `51.14s → 0.54s` (`95.29x`) | `4.22s → 0.18s` (`23.63x`) |
| 1,000 | 100 | `4,007 → 19` | `115.98s → 0.67s` (`172.95x`) | `8.97s → 0.27s` (`33.42x`) |

*Environments and limitations:* Windows measurements ran on Windows 11 (`10.0.22631`, `Python 3.14.3`, `git 2.45.1.windows.1`) with the source checkout on OneDrive-monitored NTFS and temporary repositories in `%TEMP%`. Linux measurements ran in a `python:3.12-alpine` Docker container (`Linux 6.18.58.1-WSL2 x86_64`, `Python 3.12.16`, `git 2.54.1`). Timings measure a single rolling-back component with linear history; actual wall-clock time varies with component count, tree size, disk/antivirus overhead, and batch bisection when intermediate Git objects are missing.

### Limits of what Git evidence proves

The migration alert reports a file change observed in Git history under the configured directories. An inspection without findings (`findings: []`) only means no exited commit touched paths under the configured directories—it never guarantees that a rollback is safe for the database. Confirming whether a migration actually ran, checking the live database state, and verifying backward or forward schema compatibility require operational evidence outside Git.

## Manifest v1

This example describes the stable deployment using the demo commits in the primary object form.

```json
{
  "schema_version": 1,
  "release_id": "v1",
  "manifest_type": "deploy",
  "created_at": "2026-06-01T18:00:00Z",
  "components": {
    "api": {"commit": "616366168a6200f518cbe06a5b246edca07119a4", "repository": "org/api"},
    "admin": {"commit": "85841231b68b8f5c41a19be9cc6ab5740c8481a5"},
    "frontend": {"commit": "b0f6c44da318d6e67c34cd1973870a8d65838551"}
  }
}
```

A **build** records package contents. A **deploy** records an installation reported by the deployment process. ReleaseDiff trusts these records and does not query a live environment.

Use a nonblank ID, integer version 1, a timestamp with time and UTC offset, and at least one component. Names start with an ASCII letter or digit and may also contain dots, underscores and hyphens. Commits are full 40-digit hexadecimal SHA-1s, normalized to lowercase. Optional `repository` metadata accepts null or a nonblank string. Checkout selection uses the component name. Duplicate JSON keys, repeated names and unknown fields are rejected.

The primary object form maps each component name to an object with `commit`. The generated demo files also exercise the compatible array form, where each entry carries `name` and `sha`, e.g. `"components": [{"name": "api", "sha": "616366168a6200f518cbe06a5b246edca07119a4"}]`. Both representations accept optional `repository` metadata and become frozen component records in input order. Reports sort by component name.

## Python API

Run from the checkout root after generating the demo.

```python
from pathlib import Path
from releasediff.engine import compare_manifests
from releasediff.manifest import load_manifest
from releasediff.renderers import render_json

root = Path("demo")
base = load_manifest(root / "v2.json")
target = load_manifest(root / "v3.json")
paths = {c.name: root / "repos" / c.name for m in (base, target) for c in m.components}
result = compare_manifests(base, target, paths)
print(render_json(result))
```

Pass optional `migration_dirs=["custom/migrations"]` to `compare_manifests` to override `DEFAULT_MIGRATION_DIRS`. Existing three-argument calls continue to use the four default directories. Use `evaluate_policy_gates(result, ["rollback", "migration"])` from `releasediff.engine` (or `releasediff`) to evaluate CI policy rules programmatically, and `create_snapshot` / `discover_checkouts` from `releasediff.snapshot` to build Manifest v1 snapshots from local checkouts. Use `parse_manifest(data)` for decoded input and `load_manifest(path)` for UTF-8 files to detect duplicate keys during JSON decoding.

## Reports

### Terminal · v2 → v3

```text
v2 (deploy, implantação registrada) → v3 (deploy, implantação registrada)
Veredito: MIXED_ROLLBACK (reversão combinada com outras mudanças) · Evidência: completa

admin — avançou (FORWARD)
  Entrou 2a56c30b5247 — feat(orders): add payment status to order details
  Entrou 53b70b9cd5be — fix(orders): handle pending payment status
api — voltou (ROLLBACK)
  Saiu 5d3e80b7bbdd — feat(auth): require session validation during checkout
frontend — sem alteração (UNCHANGED)
```

### Markdown · v1 → v3

```markdown
## v1 (deploy, implantação registrada) → v3 (deploy, implantação registrada)

Veredito: FORWARD (atualização da composição) · Evidência: completa

| Componente | Situação |
| --- | --- |
| admin | avançou (FORWARD) |
| api | sem alteração (UNCHANGED) |
| frontend | sem alteração (UNCHANGED) |

### admin

- Entrou 2a56c30b5247 — feat(orders): add payment status to order details
- Entrou 53b70b9cd5be — fix(orders): handle pending payment status
```

### JSON · v2 → v3

The JSON report retains full SHAs. A null `diff_stat` means no tree comparison was requested. An empty string means the trees are identical. Every component includes `migration_risk` with `state`, `findings` (each with `sha` and deduplicated sorted `paths`) and `error`.

<details>
<summary>Full JSON output</summary>

```json
{
  "base_manifest_type": "deploy",
  "base_release_id": "v2",
  "components": [
    {
      "base_sha": "85841231b68b8f5c41a19be9cc6ab5740c8481a5",
      "diff_stat": "1 file changed, 6 insertions(+), 1 deletion(-)",
      "entered": [
        {
          "sha": "2a56c30b5247b8c0c0cb7ca09574eaa7fe58acbd",
          "subject": "feat(orders): add payment status to order details"
        },
        {
          "sha": "53b70b9cd5be893787c9d964f7385db7f3e3a4c0",
          "subject": "fix(orders): handle pending payment status"
        }
      ],
      "error": null,
      "exited": [],
      "merge_bases": [
        "85841231b68b8f5c41a19be9cc6ab5740c8481a5"
      ],
      "migration_risk": {
        "error": null,
        "findings": [],
        "state": "NOT_APPLICABLE"
      },
      "missing_shas": [],
      "name": "admin",
      "reason": null,
      "state": "FORWARD",
      "target_sha": "53b70b9cd5be893787c9d964f7385db7f3e3a4c0"
    },
    {
      "base_sha": "5d3e80b7bbdde2db0e057725e625b7e739881c8a",
      "diff_stat": "1 file changed, 2 deletions(-)",
      "entered": [],
      "error": null,
      "exited": [
        {
          "sha": "5d3e80b7bbdde2db0e057725e625b7e739881c8a",
          "subject": "feat(auth): require session validation during checkout"
        }
      ],
      "merge_bases": [
        "616366168a6200f518cbe06a5b246edca07119a4"
      ],
      "migration_risk": {
        "error": null,
        "findings": [],
        "state": "COMPLETE"
      },
      "missing_shas": [],
      "name": "api",
      "reason": null,
      "state": "ROLLBACK",
      "target_sha": "616366168a6200f518cbe06a5b246edca07119a4"
    },
    {
      "base_sha": "b0f6c44da318d6e67c34cd1973870a8d65838551",
      "diff_stat": null,
      "entered": [],
      "error": null,
      "exited": [],
      "merge_bases": [],
      "migration_risk": {
        "error": null,
        "findings": [],
        "state": "NOT_APPLICABLE"
      },
      "missing_shas": [],
      "name": "frontend",
      "reason": null,
      "state": "UNCHANGED",
      "target_sha": "b0f6c44da318d6e67c34cd1973870a8d65838551"
    }
  ],
  "evidence_complete": true,
  "target_manifest_type": "deploy",
  "target_release_id": "v3",
  "verdict": "MIXED_ROLLBACK"
}
```

</details>

## Interpretation

| Component state | Meaning |
| --- | --- |
| ADDED / REMOVED | Present only in the target / base. |
| UNCHANGED | Same commit in both manifests. |
| FORWARD | The base is an ancestor of the target. |
| ROLLBACK | The target is an ancestor of the base. |
| DIVERGED | Both sides have exclusive commits and share ancestry. |
| INDETERMINATE | Evidence is insufficient. Inspect reason, missing SHAs and Git errors. |

Release rules apply in this order.

| Verdict | Condition |
| --- | --- |
| INDETERMINATE | Any component is indeterminate. Other results remain available. |
| IDENTICAL | Every component is unchanged. |
| MIXED_ROLLBACK | A rollback accompanies a forward change, divergence, addition or removal. |
| CLEAN_ROLLBACK | One or more rollbacks with only unchanged components alongside them. |
| DIVERGED | Some histories diverged and no earlier rule matched. |
| FORWARD | Remaining updates, including composition changes. |

| Exit | Meaning |
| --- | --- |
| 0 | Complete release evidence (`verdict != "INDETERMINATE"`) with no `--fail-on` policy violated, or successful `snapshot` / help. |
| 1 | Invalid arguments, unreadable input, schema error, or invalid snapshot checkout. Diagnostic on stderr. |
| 2 | Incomplete release evidence (`verdict == "INDETERMINATE"`). Takes precedence over `--fail-on`. Known results on stdout. |
| 3 | Complete release evidence, but one or more `--fail-on` policies were violated. Report on stdout; gate summary on stderr. |

### Reading migration inspection completeness

Top-level `evidence_complete` and CLI exit codes `0`/`1`/`2` describe the topological release comparison. To check whether migration file inspection itself is complete for a component, read `component.migration_risk.state`:

| `migration_risk.state` | Meaning |
| --- | --- |
| `COMPLETE` | All `exited` commits were inspected. Check `findings` (`[]` means complete inspection with no matches in configured directories). |
| `INCOMPLETE` | Uncertainty remains: either the component itself is `INDETERMINATE`, or a per-commit diff query failed (`error` records the failure while any already-proven `findings`, the topological `verdict`, and sibling components are preserved). |
| `NOT_APPLICABLE` | Out of scope: `ADDED`, `REMOVED`, `UNCHANGED` and `FORWARD` components have no `exited` commits. |

In terminal and Markdown reports (including `$GITHUB_STEP_SUMMARY`), components with `findings` display the schema alert and each `Commit que saiu: <sha> · <path>`, components with `INCOMPLETE` display an explicit incomplete-inspection notice (with local checkout paths redacted), and when `evidence_complete` is `true` alongside an `INCOMPLETE` migration inspection, the report header explicitly clarifies that completeness applies only to topology (`Evidência: completa (apenas topologia; inspeção de migrações incompleta)`).

### Shallow clones

A shallow merge can hide a path even when both endpoints and a common ancestor exist. ReleaseDiff checks whether only one endpoint reaches a boundary. For shared boundaries it checks that every apparently exclusive commit—and, when multiple visible merge bases exist, every such merge base—strictly descends from each shared boundary, guaranteeing that hidden history cannot alter exclusive commits or best common ancestors. When the graph cannot establish completeness, expect `SHALLOW_INCOMPLETE_HISTORY` or `SHALLOW_MISSING_COMMIT` with `migration_risk.state == "INCOMPLETE"` and no speculative merge bases published. Supply fuller history and retry. Git queries do not fetch missing objects.

## Architecture

```mermaid
flowchart LR
    Files[Manifest files] --> Parser[Validation]
    Parser --> Engine[Comparison engine]
    Engine --> Git[Local Git queries]
    Git --> Engine
    Engine --> Result[Typed result + migration_risk]
    Result --> Reports[Terminal / Markdown / JSON]
    Reports --> Demo[Offline demo via JSON]
```

## GitHub Actions

After installing ReleaseDiff and preparing the demo, emit JSON or terminal output while appending Markdown directly to the job summary and enforcing policy gates:

```yaml
- name: Review recovery
  working-directory: demo
  shell: bash
  run: |
    releasediff compare v2.json v3.json \
      --format json \
      --github-summary \
      --fail-on migration > report.json
```

The [demo workflow](.github/workflows/demo.yml) generates fixtures, verifies verdicts across both scenarios, uploads the offline HTML and deploys the [public demo](https://gnichet5.github.io/releaseDiff/) to GitHub Pages. [CI](.github/workflows/ci.yml) covers Windows and Ubuntu with Python 3.11 and 3.14, including isolated verification of the built wheel against the version declared in `pyproject.toml`.

## Development

From the checkout root in an active virtual environment, run the following commands. Integration tests use real temporary Git repositories.

```bash
python -m pip install -e ".[dev]"
pytest -q
ruff check .
python examples/benchmark_rollbacks.py --commits 10 100 500 1000 --runs 3
```

## Limits and roadmap

Version 1 manifests support SHA-1 Git histories and match components by name. A component rename appears as removal and addition. Equivalent changes with different commit IDs can produce different histories. Migration detection observes Git tree history under configured directory prefixes and cannot inspect live database state.

Future work could add HTTP/AWS and GitHub API manifest collection, machine-readable schema documentation, SHA-256 Git repository support and explicit component rename mapping.
