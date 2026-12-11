# ReleaseDiff

Compare releases across multiple Git repositories. ReleaseDiff reads two manifests, checks commit ancestry in local repositories, and reports which commits entered or left each component.

**[Open the interactive live demo](https://gnichet5.github.io/releaseDiff/)** to explore all nine release comparisons in your browser and check whether `v3` restored the stable `v1` release—no local installation required.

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
```

### Bash

```bash
python -m venv .venv
export PATH="$PWD/.venv/bin:$PWD/.venv/Scripts:$PATH"
python -m pip install .
python examples/generate_demo.py demo
releasediff compare demo/v2.json demo/v3.json --repos-dir demo/repos
```

Open `demo/index.html` in a browser. The offline page embeds all nine ordered comparisons. Select **Investigar a correção** to inspect the changed commits, then **Verificar retorno à versão estável** to compare v3 with v1. The UI, terminal and Markdown reports are in Portuguese.

The generator creates three SHA-1 repositories under `demo/repos`, three deployment manifests and nine JSON files in `demo/reports`. It uses fixed author details and timestamps. If an existing output conflicts, choose a fresh directory.

## Installation and CLI

Run `python -m pip install .` in the checkout with your preferred environment active. For a wheel, run `python -m pip wheel --no-deps . -w dist`, then `python -m pip install dist/releasediff-0.1.0-py3-none-any.whl`. The wheel provides the CLI and library. The demo generator and template live in the source checkout.

With the environment active, run these examples **from the demo directory**.

```bash
releasediff compare v2.json v3.json
releasediff compare v1.json v3.json --format markdown
releasediff compare v2.json v3.json --repos-dir ./repos --repo api=./repos/api --format json
```

By default the CLI resolves each component under `./repos/<name>` relative to the current working directory. Repeat `--repo` for individual overrides, quoting paths with spaces, e.g. `--repo "api=../service repos/api" --repo admin=../panel`. Each checkout must point to its worktree root. Added, removed and unchanged components need no checkout.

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

Use `parse_manifest(data)` for decoded input. Use `load_manifest(path)` for UTF-8 files to detect duplicate keys during JSON decoding.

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

The JSON report retains full SHAs. A null `diff_stat` means no tree comparison was requested. An empty string means the trees are identical.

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
| 0 | Complete evidence, including mixed rollbacks, or successful help. |
| 1 | Invalid arguments, unreadable input or schema error. Diagnostic on stderr. |
| 2 | Incomplete evidence. The report on stdout includes known results. |

### Shallow clones

A shallow merge can hide a path even when both endpoints and a common ancestor exist. ReleaseDiff checks whether only one endpoint reaches a boundary. For shared boundaries it checks that every apparently exclusive commit—and, when multiple visible merge bases exist, every such merge base—strictly descends from each shared boundary, guaranteeing that hidden history cannot alter exclusive commits or best common ancestors. When the graph cannot establish completeness, expect `SHALLOW_INCOMPLETE_HISTORY` or `SHALLOW_MISSING_COMMIT` with no speculative merge bases published. Supply fuller history and retry. Git queries do not fetch missing objects.

## Architecture

```mermaid
flowchart LR
    Files[Manifest files] --> Parser[Validation]
    Parser --> Engine[Comparison engine]
    Engine --> Git[Local Git queries]
    Git --> Engine
    Engine --> Result[Typed result]
    Result --> Reports[Terminal / Markdown / JSON]
    Reports --> Demo[Offline demo via JSON]
```

## GitHub Actions

After installing ReleaseDiff and preparing the demo, append a report to the job summary. This step preserves the comparison exit code, including 2 for incomplete evidence.

```yaml
- name: Review recovery
  working-directory: demo
  shell: bash
  run: releasediff compare v2.json v3.json --format markdown >> "$GITHUB_STEP_SUMMARY"
```

The [demo workflow](.github/workflows/demo.yml) generates fixtures, verifies both verdicts, uploads the offline HTML and deploys the [public demo](https://gnichet5.github.io/releaseDiff/) to GitHub Pages. [CI](.github/workflows/ci.yml) covers Windows and Ubuntu with Python 3.11 and 3.14, including isolated verification of the built wheel.

## Development

From the checkout root in an active virtual environment, run the following commands. Integration tests use real temporary Git repositories.

```bash
python -m pip install -e ".[dev]"
pytest -q
ruff check .
```

## Limits and roadmap

Version 1 supports SHA-1 Git histories and matches components by name. A rename appears as removal and addition. Equivalent changes with different commit IDs can produce different histories. The demo is a fixed scenario. Use the CLI for your own manifests.

Future work could add machine-readable schema documentation, SHA-256 Git repository support and explicit component rename mapping.
