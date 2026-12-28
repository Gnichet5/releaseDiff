# Changelog

All notable changes to ReleaseDiff are documented in this file.

## [0.3.0] - 2026-12-28

### Added

- **`releasediff snapshot <release_id>` subcommand:** auto-generate schema-validated Manifest v1 JSON from local Git checkouts (`--repos-dir`, repeatable `--repo nome=caminho` overrides, `--type deploy|build`, `--created-at ISO8601`, `--with-remote` to normalize `origin` URLs into `owner/repo` while omitting local paths, and `--out PATH` for UTF-8 LF file output).
- **CI/CD policy gates (`--fail-on`):** add repeatable `--fail-on {rollback,diverged,migration}` on `releasediff compare` plus `evaluate_policy_gates(result, fail_on)` and `PolicyViolation` in `releasediff.engine` / `releasediff`. Violations exit with code `3` and print a concise Portuguese summary to `stderr` while keeping `--format json` stdout 100% pure parseable JSON (incomplete Git evidence preserves precedence with exit code `2`).
- **Native Markdown summaries:** add `--summary-file PATH` (UTF-8 LF file output alongside any stdout `--format`) and `--github-summary` (appends Markdown directly to `$GITHUB_STEP_SUMMARY`, emitting a non-fatal warning on `stderr` when unset).

## [0.2.0] - 2026-12-13

### Added

- **Rollback and divergence migration alerts:** inspect `exited` commits in `ROLLBACK` and `DIVERGED` components against their true first parent (or the empty tree exclusively for genuine root commits with zero parents), flagging additions, edits, deletions, and both sides of renames even when base and target trees are identical.
- **Watched directories and CLI override:** watch `migrations/`, `database/migrations/`, `alembic/versions/` and `db/migrate/` by default with strict directory boundaries (`migrations_backup/` does not match `migrations/`). Add repeatable `--migration-dir PATH` on the CLI and optional `migration_dirs` on `compare_manifests` to replace defaults per invocation.
- **Structured `migration_risk` contract:** add `migration_risk` (`state`: `COMPLETE`, `INCOMPLETE`, `NOT_APPLICABLE`; `findings` with `sha` and deduplicated sorted `paths`; `error`) to every component in JSON reports while preserving Manifest v1, existing Python API signatures, `evidence_complete` semantics, and exit codes `0`, `1`, and `2`.
- **Byte-accurate path preservation and reversible display:** read NUL-delimited Git path streams as raw bytes before reversible `surrogateescape` UTF-8 decoding (preserving `CR`, `LF`, `CRLF`, literal backslashes, and non-UTF-8 bytes in JSON) and render control characters, Unicode line/paragraph separators (`U+2028`, `U+2029`), raw bytes, and backslashes distinctly on a single line in terminal and Markdown reports.
- **Interactive demo and benchmark tooling:** add a reproducible migration rollback scenario (`demo/migration/`, `a → b → c`) with an explicit scenario switcher in `demo/index.html` (preserving all `v0.1.0` demo commits and SHAs) and a standard-library benchmark script (`examples/benchmark_rollbacks.py`).

### Performance

- **Bounded-batch Git inspection:** replace per-commit Git subprocess calls with bounded stdin batches (`COMMIT_BATCH_SIZE = 256` via `git cat-file --batch` and `git diff-tree --stdin`), bisecting automatically only when an intermediate Git object fails so proven findings before and after a missing tree are retained.
- **Measured results (3 runs per scenario, repository setup excluded, 10% of exited commits touching migrations, identical JSON outputs verified):**
  - *Git subprocess count:* reduced from `47 / 407 / 2,007 / 4,007` to `10 / 10 / 13 / 19` for `10 / 100 / 500 / 1,000` exited commits.
  - *Windows 11 (`10.0.22631`, Python `3.14.3`, Git `2.45.1.windows.1`):* median CLI comparison time reduced from `1.33s → 0.45s` (10 commits), `10.51s → 0.41s` (100), `51.14s → 0.54s` (500), and `115.98s → 0.67s` (1,000 commits, `172.95x` speedup).
  - *Linux container (`Linux 6.18.58.1-WSL2 x86_64`, Python `3.12.16`, Git `2.54.1`):* median CLI comparison time reduced from `0.19s → 0.12s` (10 commits), `0.97s → 0.13s` (100), `4.22s → 0.18s` (500), and `8.97s → 0.27s` (1,000 commits, `33.42x` speedup).
  - *Limitations:* benchmarks reflect single-component linear histories on local storage (Windows NTFS with OneDrive/Defender active; Linux Alpine container on WSL2); real latencies depend on component count, tree width, I/O contention, and error-isolation bisection on corrupted repositories.

### Security and Diagnostics

- Redact local checkout paths (`<checkout>`) from `GitError` and `migration_risk.error` diagnostics in shareable reports.
- Clarify in terminal and Markdown headings when `Evidência: completa` applies only to topology alongside an `INCOMPLETE` migration inspection.
- Document RFC 8259 interoperability limits for non-UTF-8 raw path bytes serialized as lone surrogates (`\udcff`) by Python's JSON encoder.

## [0.1.0] - 2026-12-10

- Initial release: Manifest v1 validation (`parse_manifest`, `load_manifest`), local read-only Git ancestry comparison with shallow-clone completeness proofs, terminal/Markdown/JSON Portuguese reports, offline interactive HTML demo, and Windows/Ubuntu CI + GitHub Pages workflows with zero runtime dependencies.
