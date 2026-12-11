# ReleaseDiff

Use Python 3.11 ou superior. O pacote fica em `src/releasediff`.
Instale o ambiente de desenvolvimento com `python -m pip install -e ".[dev]"`.
Valide as mudanças com `pytest -q` e `ruff check .`.

Centralize o contrato do manifesto em `parse_manifest`. Os testes de Git
usam repositórios temporários reais.
