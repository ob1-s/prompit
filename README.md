# prompit

Turn any codebase into a single markdown file that LLMs can understand.

```bash
# Install from source (PyPI version pending update)
uv tool install git+https://github.com/ob1-s/prompit.git
```

## Quickstart

```bash
# Dump the current directory into a file
prompit -o context.md

# Then paste context.md into your LLM, or:
cat context.md | pbcopy
```

## What it does

Prompit walks your project, reads every text file, and outputs clean markdown with:

- **Smart .gitignore support** — uses `git ls-files` in git repos, falls back to `pathspec` parsing elsewhere. Same result either way.
- **Large file truncation** — files over 1MB are truncated with a notice instead of blowing up context.
- **Binary file skipping** — images, compiled files, etc. are silently excluded.

## CLI Reference

| Flag | Short | Description |
|------|-------|-------------|
| `[PATHS]...` | | Directories or files to analyze (default: `.`) |
| `--ignore` | `-i` | Glob patterns to exclude (e.g. `-i '*.md' -i tests/`) |
| `--add` | `-a` | Force-include files even if gitignored (e.g. `-a .env`) |
| `--output` | `-o` | Write to file instead of stdout (the output file is automatically excluded from the dump) |
| `--list` | `-l` | List matched files as a tree (no content) |
| `--interactive` | `-t`, `--tui` | Open an interactive tree to manually toggle files before dumping |
| `--structure` | `-s` | Append directory tree to the output |
| `--extensions` | `-e` | Show file extension breakdown |
| `--from-dump` | | Re-run prompit using the exact filters from a previous dump file. Incremental to additional flags. |
| `--no-default-excludes` | | Include `.git/`, `node_modules/`, etc. |
| `--version` | `-v` | Print version |

## Examples

```bash
# Ignore tests and markdown, output to file
prompit -i tests/ -i '*.md' -o context.md

# Force-include a gitignored config
prompit -a .env -o context.md

# See what files would be included
prompit -l

# Interactively pick files to dump to context.md
prompit -t -o context.md

# Multiple targets
prompit src/ docs/

# Re-run prompit list using exactly the same configuration from a previous dump
prompit --from-dump context.md -l
```

## Python API

```python
from prompit import FileManager, get_promptified_repo, list_files

# Quick one-liner
output = get_promptified_repo(".", show_structure=True)

# Full control
fm = FileManager(
    directory=".",
    exclude_patterns=["tests/", "*.md"],
    add_patterns=[".env"],
)

# Stream chunks (flat memory usage)
for chunk in fm.iter_promptified_repo():
    print(chunk, end="")

# Or get everything at once
full_output = fm.get_promptified_repo()
```

## Priority Rules

When flags conflict, this is the hierarchy:

1. **`-a` (add)** always wins — overrides both `.gitignore` and `-i`
2. **`.gitignore`** is respected by default
3. **`-i` (ignore)** excludes on top of `.gitignore`

## `.prompitignore`

Drop a `.prompitignore` file in your project root. Same syntax as `.gitignore`. These patterns are applied in addition to `.gitignore`.