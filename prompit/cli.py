import sys
import os
import re
import shlex
from pathlib import Path
from typing import List, Optional
from importlib.metadata import version
import typer

from . import module


app = typer.Typer(
    add_completion=False,
    help="Prompit – CLI tool to promptify entire codebases for LLMs.",
    context_settings={"help_option_names": ["-h", "--help"]},
)


def version_callback(value: bool):
    if value:
        v = version("prompit")
        typer.echo(f"prompit {v}")
        raise typer.Exit()


def _resolve_patterns(raw_patterns: List[str]) -> List[str]:
    """Resolve shell-expanded wildcards or literal filenames."""
    resolved = []
    for pattern in raw_patterns:
        if ("*" in pattern or "?" in pattern) and os.path.exists(pattern):
            resolved.append(pattern)
        elif os.path.exists(pattern) and not os.path.isdir(pattern):
            resolved.append(pattern)
        else:
            resolved.append(pattern)
    return resolved


def extract_command_from_dump(filepath: str) -> Optional[str]:
    """Extract the prompit command from a dump file's metadata comment."""
    content = Path(filepath).read_text(encoding="utf-8")
    match = re.search(r"<!-- prompit: (.+?) -->\s*$", content)
    if match:
        return match.group(1)
    return None


def print_rich_tree(struct_dict: dict, root_name: str = "Project Structure"):
    """Render a beautiful terminal tree using Rich."""
    from rich import print as rprint
    from rich.tree import Tree

    tree = Tree(f"[bold blue]{root_name}[/bold blue]")

    def build(node_dict, parent_tree):
        for k, v in sorted(node_dict.items()):
            if v is None:
                parent_tree.add(f"[white]{k}[/white]")
            else:
                branch = parent_tree.add(f"[bold blue]{k}[/bold blue]")
                build(v, branch)

    build(struct_dict, tree)
    rprint(tree)


def handle_output(
    manager: module.FileManager,
    out_file,
    extensions: bool,
    list_files: bool,
    structure: bool,
    print_tree_to_stdout: bool,
):
    """Shared output logic for the CLI."""

    def write_output(text: str, end: str = "\n"):
        if out_file:
            out_file.write(text + end)
        else:
            if end == "\n":
                typer.echo(text)
            else:
                sys.stdout.write(text + end)
                sys.stdout.flush()

    if extensions:
        exts = manager.get_extensions()
        total = sum(exts.values())
        write_output("# File Extensions:\n")
        for ext, count in exts.items():
            pct = (count / total * 100) if total else 0.0
            write_output(f"{ext}: {count} files ({pct:.1f}%)")
        write_output(f"\n{total} total files matched")

    elif list_files:
        files = manager.list_files()
        write_output(f"{len(files)} selected files\n")

        rel_filepaths = [p.relative_to(manager.directory) for p in files]
        struct_dict = manager._build_tree(rel_filepaths)

        # If writing to terminal directly, show pretty tree!
        if print_tree_to_stdout:
            print_rich_tree(struct_dict)
        else:
            write_output("\n# Project Structure:\n\n" + manager._format_structure(struct_dict))

    else:
        if out_file:
            # Stream chunks to disk — flat memory regardless of repo size
            for chunk in manager.iter_promptified_repo(show_structure=structure):
                out_file.write(chunk)
        else:
            write_output(manager.get_promptified_repo(show_structure=structure))


@app.command()
def cli_main(
    paths: Optional[List[str]] = typer.Argument(
        None, help="Directory or specific files to analyze"
    ),
    ignore: Optional[List[str]] = typer.Option(
        None, "-i", "--ignore", help="Patterns to ignore (e.g., -i '*.md')"
    ),
    add: Optional[List[str]] = typer.Option(
        None, "-a", "--add", help="Patterns to explicitly add, overriding ignores"
    ),
    no_default_excludes: bool = typer.Option(
        False, "--no-default-excludes", help="Disable default exclusions like .git or node_modules"
    ),
    list_files: bool = typer.Option(
        False, "-l", "--list", help="List all files matching the current patterns"
    ),
    interactive: bool = typer.Option(
        False,
        "-t",
        "--interactive",
        "--tui",
        help="Open an interactive tree to filter selected files",
    ),
    structure: bool = typer.Option(
        False, "-s", "--structure", help="Include the directory structure in the output"
    ),
    extensions: bool = typer.Option(
        False, "-e", "--extensions", help="List all file extensions found"
    ),
    output: Optional[str] = typer.Option(
        None, "-o", "--output", help="Write output to FILE instead of stdout"
    ),
    from_dump: Optional[str] = typer.Option(
        None, "--from-dump", help="Re-run prompit using the exact filters from a previous dump file"
    ),
    show_version: bool = typer.Option(
        False,
        "-v",
        "--version",
        callback=version_callback,
        is_eager=True,
        help="Show installed version",
    ),
):
    add_patterns = _resolve_patterns(add) if add else []
    exclude_patterns = _resolve_patterns(ignore) if ignore else []

    if from_dump:
        command = extract_command_from_dump(from_dump)
        if command:
            try:
                # Parse the previous command
                split_cmd = shlex.split(command)

                if split_cmd and split_cmd[0] == "prompit":
                    split_cmd = split_cmd[1:]

                i = 0
                while i < len(split_cmd):
                    token = split_cmd[i]
                    if token in ("-i", "--ignore") and i + 1 < len(split_cmd):
                        exclude_patterns.append(split_cmd[i + 1])
                        i += 2
                    elif token in ("-a", "--add") and i + 1 < len(split_cmd):
                        add_patterns.append(split_cmd[i + 1])
                        i += 2
                    else:
                        i += 1

                # Resolve extracted patterns just like the CLI inputs
                exclude_patterns = _resolve_patterns(exclude_patterns)
                add_patterns = _resolve_patterns(add_patterns)

                typer.secho(f"Loaded context from {from_dump}", fg=typer.colors.CYAN, err=True)
            except Exception as e:
                typer.secho(
                    f"Could not parse command from dump: {e}", fg=typer.colors.YELLOW, err=True
                )
        else:
            typer.secho(f"No prompit command found in {from_dump}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

    target_paths = paths if paths else ["."]

    # Construct a clean base command stripping out TUI and context load flags
    clean_args = []
    i = 1
    while i < len(sys.argv):
        val = sys.argv[i]
        if val in ("-t", "--tui", "--interactive"):
            i += 1
        elif val in ("--from-dump",):
            i += 2
        elif val in ("-i", "--ignore", "-a", "--add"):
            i += 2
        else:
            clean_args.append(val)
            i += 1

    base_command_str = "prompit " + shlex.join(clean_args)
    if base_command_str == "prompit ":
        base_command_str = "prompit"

    # Safe shell quoting for complex arguments like -i "folder name"
    command_str = "prompit " + shlex.join(sys.argv[1:])

    out_file = None
    out_file_path = None
    if output:
        try:
            out_file_path = Path(output).resolve()
            # File is intentionally not opened until after TUI confirmation
        except Exception as e:
            typer.secho(f"Error opening output file: {e}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)

    try:
        for path in target_paths:
            try:
                manager = module.FileManager(
                    directory=path,
                    exclude_patterns=exclude_patterns,
                    add_patterns=add_patterns,
                    no_default_excludes=no_default_excludes,
                    out_file_path=out_file_path,
                )
            except FileNotFoundError as e:
                typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
                continue

            if interactive:
                from .interactive import run_tui

                pre_selected_files = manager.list_files()

                # Unbounded manager captures the whole tree bypassing standard -i/-a flags
                full_manager = module.FileManager(
                    directory=path,
                    exclude_patterns=[],  # clear user ignores
                    add_patterns=[],  # clear user adds
                    no_default_excludes=no_default_excludes,
                    out_file_path=out_file_path,
                )

                all_files_set = set(full_manager.list_files()) | set(pre_selected_files)
                all_files = sorted(list(all_files_set))

                tui_result = run_tui(
                    all_files,
                    manager.directory,
                    pre_selected_files=set(pre_selected_files),
                    base_command=base_command_str,
                )

                if tui_result is None:
                    # User cancelled
                    raise typer.Exit()

                selected_files, command_str = tui_result

                manager = module.FileManager(
                    directory=path,
                    exclude_patterns=exclude_patterns,
                    add_patterns=add_patterns,
                    no_default_excludes=no_default_excludes,
                    out_file_path=out_file_path,
                    explicit_files=selected_files,
                )

            # Lazy-open the output file only after interactive prompts succeed
            if output and out_file is None:
                out_file = open(output, "w", encoding="utf-8")

            # Separate output cleanly if multiple paths are provided
            if len(target_paths) > 1:
                header = f"\n=== Analyzing: {path} ===\n"
                if out_file:
                    out_file.write(header)
                else:
                    typer.secho(header, fg=typer.colors.CYAN)

            print_tree_to_stdout = not out_file and sys.stdout.isatty()

            handle_output(
                manager=manager,
                out_file=out_file,
                extensions=extensions,
                list_files=list_files,
                structure=structure,
                print_tree_to_stdout=print_tree_to_stdout,
            )

        if out_file:
            out_file.write(f"\n\n<!-- prompit: {command_str} -->")

    finally:
        if out_file:
            out_file.close()
            typer.secho(f"Output written to: {output}", fg=typer.colors.GREEN, err=True)


def main():
    app()


if __name__ == "__main__":
    main()
