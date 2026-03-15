import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union
from .utils import MAX_FILE_BYTES, format_bytes
import subprocess
import hashlib
import os
from pathspec import PathSpec

_BACKTICK_RE = re.compile(r"(`{3,})")


def is_binary_file(file_path) -> bool:
    try:
        with open(file_path, "rb") as f:
            chunk = f.read(8192)
        return b"\x00" in chunk
    except Exception:
        # If we can't read it (permissions, dead symlink, etc), skip it
        return True


def _pattern_can_match_inside(pattern: str, dir_rel_path: str) -> bool:
    """
    Checks if a gitignore pattern could potentially match files inside an ignored directory.
    This prevents pruning directories that house specifically added (--add) files.
    """
    p = pattern.strip()
    if p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")

    if not p or p.startswith("!"):
        return False

    p_no_trailing = p.rstrip("/")
    if "/" not in p_no_trailing:
        return True

    parts = p_no_trailing.split("/")
    literal_parts = []
    for part in parts:
        if any(c in part for c in ["*", "?", "["]):
            break
        literal_parts.append(part)

    if not literal_parts:
        return True

    literal_prefix = "/".join(literal_parts) + "/"

    if literal_prefix.startswith(dir_rel_path) or dir_rel_path.startswith(literal_prefix):
        return True

    return False


def _any_add_pattern_matches_inside(add_patterns: List[str], dir_rel_path: str) -> bool:
    for pattern in add_patterns:
        if _pattern_can_match_inside(pattern, dir_rel_path):
            return True
    return False


# ---------------------------------------------------------------------------
# Pure formatting helpers (no I/O, easy to test)
# ---------------------------------------------------------------------------


def _compute_fence(data: str) -> str:
    """Return the shortest backtick fence that won't collide with the file content."""
    if "```" not in data:
        return "```"
    backtick_matches = _BACKTICK_RE.findall(data)
    if backtick_matches:
        longest = max(len(m) for m in backtick_matches)
        return "`" * (longest + 1)
    return "```"


def _format_file_block(rel_path: str, data: str, suffix: str = "") -> str:
    """Format a single file's content as a markdown code block with a heading."""
    fence = _compute_fence(data)
    lang = suffix.lstrip(".")
    return f"### `{rel_path}`\n{fence}{lang}\n{data}\n{fence}\n\n"


def _format_duplicate_block(rel_path: str, original_path: str) -> str:
    """Format a duplicate-file notice."""
    return f"### `{rel_path}`\n```\nThis file is identical to {original_path}\n```\n\n"


class FileManager:
    """
    Manages file operations for the prompit package.
    Handles gitignore patterns, file listing, and structure generation.
    """

    def __init__(
        self,
        directory: Union[str, Path] = ".",
        include_patterns: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
        add_patterns: Optional[List[str]] = None,
        no_default_excludes: bool = False,
        out_file_path: Optional[Path] = None,
        explicit_files: Optional[List[Path]] = None,
    ):
        target = Path(directory).resolve()
        if not target.exists():
            raise FileNotFoundError(f"Path {target} does not exist")

        self.is_file_target = target.is_file()
        if self.is_file_target:
            self.directory = target.parent
            self.target_file = target
        else:
            self.directory = target
            self.target_file = None

        self.include_patterns = include_patterns or []
        self.exclude_patterns = exclude_patterns or []
        self.add_patterns = add_patterns or []
        self.no_default_excludes = no_default_excludes
        self.out_file_path = out_file_path
        self.explicit_files = explicit_files
        self.gitignore_spec = self._get_gitignore_spec()
        self.max_file_bytes: int = MAX_FILE_BYTES

    def _get_gitignore_spec(self) -> PathSpec:
        gitignore_lines = []

        root_gitignore = self.directory / ".gitignore"
        if root_gitignore.exists():
            gitignore_lines.extend(
                root_gitignore.read_text(encoding="utf-8", errors="ignore").splitlines()
            )

        prompitignore = self.directory / ".prompitignore"
        if prompitignore.exists():
            gitignore_lines.extend(
                [
                    line
                    for line in prompitignore.read_text(
                        encoding="utf-8", errors="ignore"
                    ).splitlines()
                    if line.strip() and not line.startswith("#")
                ]
            )

        unique_lines = []
        for line in gitignore_lines:
            if line not in unique_lines:
                unique_lines.append(line)

        return PathSpec.from_lines("gitignore", unique_lines)

    def list_files(self) -> List[Path]:
        if self.explicit_files is not None:
            return self.explicit_files

        if self.is_file_target:
            return [self.target_file] if not is_binary_file(self.target_file) else []

        default_excludes = []
        if not self.no_default_excludes:
            default_excludes = [
                ".git/",
                ".gitignore",
                ".prompitignore",
                "__pycache__/",
                ".venv/",
                "venv/",
                "node_modules/",
                "dist/",
                "build/",
                ".idea/",
                ".vscode/",
            ]
        all_exclude_patterns = default_excludes + self.exclude_patterns

        include_spec = (
            PathSpec.from_lines("gitignore", self.include_patterns)
            if self.include_patterns
            else None
        )

        exclude_spec = PathSpec.from_lines("gitignore", all_exclude_patterns)

        add_spec = (
            PathSpec.from_lines("gitignore", self.add_patterns) if self.add_patterns else None
        )

        matching_files: List[str] = []
        added_files: List[str] = []

        # Pre-compute directory prefix for fast relative path computation via string ops
        dir_str = str(self.directory)
        dir_prefix = dir_str + os.sep if not dir_str.endswith(os.sep) else dir_str
        dir_prefix_len = len(dir_prefix)
        out_file_str = str(self.out_file_path) if self.out_file_path else None

        git_dir = self.directory / ".git"
        git_candidates: Optional[List[str]] = None
        if git_dir.exists() and include_spec is None:
            try:
                result = subprocess.run(
                    [
                        "git",
                        "-C",
                        dir_str,
                        "ls-files",
                        "-c",
                        "-o",
                        "--exclude-standard",
                        "-z",
                    ],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                git_candidates = [
                    p for p in result.stdout.decode("utf-8", errors="ignore").split("\x00") if p
                ]
            except (subprocess.CalledProcessError, FileNotFoundError) as exc:
                raise RuntimeError(
                    f"Git directory exists at {git_dir} but `git ls-files` failed. "
                    f"Ensure git is installed and the repository is not corrupted.\n"
                    f"Original error: {exc}"
                ) from exc

        def consider(rel_path_str: str):
            rel_norm = rel_path_str.replace("\\", "/")

            is_added = add_spec and add_spec.match_file(rel_norm)

            if not is_added:
                if exclude_spec.match_file(rel_norm):
                    return
                if self.gitignore_spec.match_file(rel_norm):
                    return
                if include_spec and not include_spec.match_file(rel_norm):
                    return

            full_path_str = os.path.join(dir_str, rel_path_str)

            if not os.path.isfile(full_path_str):
                return

            if out_file_str and os.path.realpath(full_path_str) == out_file_str:
                return

            if is_binary_file(full_path_str):
                return

            if is_added:
                added_files.append(full_path_str)
            else:
                matching_files.append(full_path_str)

        if git_candidates is not None:
            for rel in git_candidates:
                consider(rel)

            # Secondary targeted pass: If --add is used, we must fetch those specific files
            # bypassing standard gitignore, without leaking other ignored directories.
            if add_spec:
                for root, dirs, files in os.walk(self.directory, topdown=True):
                    rel_root_str = (
                        root[dir_prefix_len:].replace(os.sep, "/")
                        if len(root) > len(dir_str)
                        else ""
                    )

                    for d in reversed(dirs):
                        dir_rel_path = (rel_root_str + "/" + d + "/") if rel_root_str else (d + "/")
                        if not _any_add_pattern_matches_inside(self.add_patterns, dir_rel_path):
                            dirs.remove(d)

                    for f in files:
                        rel_path = (rel_root_str + "/" + f) if rel_root_str else f
                        if add_spec.match_file(rel_path):
                            consider(rel_path)
        else:
            for root, dirs, files in os.walk(self.directory, topdown=True):
                rel_root_str = (
                    root[dir_prefix_len:].replace(os.sep, "/") if len(root) > len(dir_str) else ""
                )

                for d in reversed(dirs):
                    dir_rel_path = (rel_root_str + "/" + d + "/") if rel_root_str else (d + "/")

                    is_added = add_spec and add_spec.match_file(dir_rel_path)
                    if not is_added:
                        is_ignored = exclude_spec.match_file(
                            dir_rel_path
                        ) or self.gitignore_spec.match_file(dir_rel_path)
                        if is_ignored:
                            if self.add_patterns and _any_add_pattern_matches_inside(
                                self.add_patterns, dir_rel_path
                            ):
                                pass
                            else:
                                dirs.remove(d)

                for f in files:
                    rel_path = (rel_root_str + "/" + f) if rel_root_str else f
                    consider(rel_path)

        all_files = set(matching_files) | set(added_files)
        return sorted(Path(f) for f in all_files)

    def _build_tree(self, filepaths: List[Path]) -> Dict[str, Any]:
        """Convert a list of relative paths into a nested dictionary tree."""
        structure = {}
        for file_path in filepaths:
            parts = file_path.parts
            current = structure
            for part in parts[:-1]:
                if part not in current:
                    current[part] = {}
                current = current[part]
            current[parts[-1]] = None
        return structure

    def get_structure(self) -> str:
        files = self.list_files()
        rel_paths = [f.relative_to(self.directory) for f in files]
        structure = self._build_tree(rel_paths)
        return self._format_structure(structure)

    def _format_structure(self, structure: Dict[str, Any], indent: str = "") -> str:
        result = []
        for name, contents in sorted(structure.items()):
            if contents is None:
                result.append(f"{indent}|-- {name}")
            else:
                result.append(f"{indent}|-- {name}")
                if contents:
                    result.append(self._format_structure(contents, indent + "    "))
        return "\n".join(result)

    # ------------------------------------------------------------------
    # Generator-based promptification (flat memory usage)
    # ------------------------------------------------------------------

    def iter_promptified_repo(self, show_structure: bool = False) -> Iterator[str]:
        """
        Yield formatted markdown chunks one file at a time.

        Keeps memory usage proportional to a single file rather than the
        entire repository.  The CLI writes each chunk to disk/stdout
        immediately instead of buffering the full output in memory.
        """
        files = self.list_files()

        title = (
            f"File {self.target_file.name}"
            if self.is_file_target
            else f"Whole codebase for `{self.directory.name}`"
        )
        yield f"# {title}\n\n"

        content_hashes: Dict[str, str] = {}  # hash -> rel_path string
        max_bytes = self.max_file_bytes

        # Pre-compute directory prefix for fast relative path via string slicing
        dir_str = str(self.directory)
        dir_prefix = dir_str + os.sep if not dir_str.endswith(os.sep) else dir_str
        dir_prefix_len = len(dir_prefix)

        for file_path in files:
            # Fast relative path via string slicing instead of Path.relative_to()
            file_str = str(file_path)
            rel_path_str = file_str[dir_prefix_len:]

            with open(file_str, "rb") as f:
                raw_content = f.read(max_bytes)
                is_truncated = f.read(1) != b""

            # Skip binary files (null byte check)
            if b"\x00" in raw_content:
                continue

            file_hash = hashlib.sha256(raw_content).hexdigest()

            if file_hash in content_hashes and raw_content:
                yield _format_duplicate_block(rel_path_str, content_hashes[file_hash])
                continue

            content_hashes[file_hash] = rel_path_str

            data = raw_content.decode("utf-8", errors="replace")

            if is_truncated:
                data += f"\n\n... [TRUNCATED BECAUSE OF SIZE LIMIT ({format_bytes(max_bytes)})] ..."

            # Get suffix via string ops — match Path.suffix behavior
            basename = rel_path_str.rsplit("/", 1)[-1]
            dot_idx = basename.rfind(".")
            suffix = basename[dot_idx:] if dot_idx > 0 else ""

            yield _format_file_block(rel_path_str, data, suffix)

        if show_structure and not self.is_file_target:
            rels = [p.relative_to(self.directory) for p in files]
            struct_dict = self._build_tree(rels)
            yield "\n# Project Structure:\n\n" + self._format_structure(struct_dict)

    def get_promptified_repo(self, show_structure: bool = False) -> str:
        """
        Return the full promptified output as a single string.

        Convenience wrapper around iter_promptified_repo for the Python API
        and backward compatibility.
        """
        return "".join(self.iter_promptified_repo(show_structure=show_structure)).strip()

    def get_extensions(self) -> Dict[str, int]:
        files = self.list_files()
        extensions = {}
        for file_path in files:
            ext = file_path.suffix
            if ext:
                extensions[ext] = extensions.get(ext, 0) + 1
            else:
                extensions["(no extension)"] = extensions.get("(no extension)", 0) + 1
        return dict(sorted(extensions.items(), key=lambda x: x[1], reverse=True))


# ---------------------------------------------------------------------------
# Convenience functions (public Python API)
# ---------------------------------------------------------------------------


def list_files(
    directory: str = ".",
    include_files: Optional[List[str]] = None,
    ignore_files: Optional[List[str]] = None,
    no_default_excludes: bool = False,
) -> List[str]:
    manager = FileManager(
        directory=directory,
        include_patterns=include_files,
        exclude_patterns=ignore_files,
        no_default_excludes=no_default_excludes,
    )
    return [str(f) for f in manager.list_files()]


def get_repo_structure(
    directory: str = ".",
    include_files: Optional[List[str]] = None,
    ignore_files: Optional[List[str]] = None,
    filepaths: Optional[List[str]] = None,
    no_default_excludes: bool = False,
) -> str:
    manager = FileManager(
        directory=directory,
        include_patterns=include_files,
        exclude_patterns=ignore_files,
        no_default_excludes=no_default_excludes,
    )
    if filepaths:
        paths = [Path(p) for p in filepaths]
        structure = manager._build_tree(paths)
        return "\n# Project Structure:\n\n" + manager._format_structure(structure)
    else:
        return "\n# Project Structure:\n\n" + manager.get_structure()


def get_promptified_repo(
    directory: str = ".",
    include_files: Optional[List[str]] = None,
    ignore_files: Optional[List[str]] = None,
    show_structure: bool = False,
    no_default_excludes: bool = False,
) -> str:
    manager = FileManager(
        directory=directory,
        include_patterns=include_files,
        exclude_patterns=ignore_files,
        no_default_excludes=no_default_excludes,
    )
    return manager.get_promptified_repo(
        show_structure=show_structure,
    )


def get_extensions(
    directory: str = ".",
    include_files: Optional[List[str]] = None,
    ignore_files: Optional[List[str]] = None,
    no_default_excludes: bool = False,
) -> Dict[str, int]:
    manager = FileManager(
        directory=directory,
        include_patterns=include_files,
        exclude_patterns=ignore_files,
        no_default_excludes=no_default_excludes,
    )
    return manager.get_extensions()
