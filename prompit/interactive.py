import curses
from pathlib import Path
from typing import List, Optional, Tuple
from .utils import format_bytes


class Node:
    def __init__(self, name: str, is_dir: bool, full_path: Optional[Path] = None):
        self.name = name
        self.is_dir = is_dir
        self.full_path = full_path
        self.children: List["Node"] = []
        self.is_expanded = True
        self.is_checked = True
        self.lines = 0
        self.bytes = 0

    @property
    def check_state(self) -> int:
        # 0: unchecked, 1: partial, 2: checked
        if not self.is_dir or not self.children:
            return 2 if self.is_checked else 0

        states = [c.check_state for c in self.children]
        if all(s == 2 for s in states):
            return 2
        if all(s == 0 for s in states):
            return 0
        return 1

    @property
    def selected_files(self) -> int:
        if not self.is_dir:
            return 1 if self.is_checked else 0
        return sum(c.selected_files for c in self.children)

    @property
    def selected_lines(self) -> int:
        if not self.is_dir:
            return self.lines if self.is_checked else 0
        return sum(c.selected_lines for c in self.children)

    @property
    def selected_bytes(self) -> int:
        if not self.is_dir:
            return self.bytes if self.is_checked else 0
        return sum(c.selected_bytes for c in self.children)

    def add_child(self, node: "Node"):
        self.children.append(node)

    def toggle_check(self, state: bool):
        self.is_checked = state
        for c in self.children:
            c.toggle_check(state)

    def toggle_extension(self, ext: str, state: bool):
        if not self.is_dir and self.full_path:
            my_ext = self.full_path.suffix or "(none)"
            if my_ext == ext:
                self.is_checked = state
        for c in self.children:
            c.toggle_extension(ext, state)


def build_tree(
    files: List[Path], base_dir: Path, pre_selected_files: Optional[set[Path]] = None
) -> List[Node]:
    root_nodes = {}
    for f in files:
        try:
            rel = f.relative_to(base_dir)
        except ValueError:
            rel = f

        parts = rel.parts
        current_dict = root_nodes
        parent_node = None

        for i, part in enumerate(parts):
            is_last = i == len(parts) - 1

            if part not in current_dict:
                node = Node(name=part, is_dir=not is_last, full_path=f if is_last else None)
                if is_last and f.exists() and f.is_file():
                    try:
                        content = f.read_bytes()
                        node.bytes = len(content)
                        # Empty files have 0 lines, otherwise count newlines + 1 (roughly)
                        # but accurately calculating by splitting
                        if content:
                            node.lines = len(content.split(b"\n"))
                    except Exception:
                        pass
                    if pre_selected_files is not None:
                        # only check it if it matched the pre-filter
                        node.is_checked = f in pre_selected_files

                if parent_node:
                    parent_node.add_child(node)
                current_dict[part] = {"__node__": node}

            parent_node = current_dict[part]["__node__"]
            current_dict = current_dict[part]

    res = []
    for k, v in root_nodes.items():
        res.append(v["__node__"])
    return res


class TreeApp:
    def __init__(self, stdscr, nodes: List[Node], base_dir: Path, base_command: str):
        self.stdscr = stdscr
        self.nodes = sorted(nodes, key=lambda n: (not n.is_dir, n.name.lower()))
        self.base_dir = base_dir
        self.base_command = base_command

        def sort_children(n):
            n.children.sort(key=lambda c: (not c.is_dir, c.name.lower()))
            for c in n.children:
                sort_children(c)

        for n in self.nodes:
            sort_children(n)

        self.flat_list = []
        self.cursor_idx = 0
        self.scroll_offset = 0

        # Extensions view state
        self.current_view = "tree"

        exts = set()

        def get_exts(n_list):
            for n in n_list:
                if n.is_dir:
                    get_exts(n.children)
                elif n.full_path:
                    exts.add(n.full_path.suffix or "(none)")

        get_exts(self.nodes)

        self.extensions = sorted(list(exts))
        self.ext_cursor_idx = 0
        self.ext_scroll_offset = 0
        self.confirmed = False

    def get_ext_state(self, ext: str) -> int:
        states = []

        def traverse(n_list):
            for n in n_list:
                if n.is_dir:
                    traverse(n.children)
                elif n.full_path:
                    my_ext = n.full_path.suffix or "(none)"
                    if my_ext == ext:
                        states.append(2 if n.is_checked else 0)

        traverse(self.nodes)

        if not states:
            return 0
        if all(s == 2 for s in states):
            return 2
        if all(s == 0 for s in states):
            return 0
        return 1

    def flatten(self):
        self.flat_list = []

        def traverse(nodes, depth=0):
            for n in nodes:
                self.flat_list.append((n, depth))
                if n.is_dir and n.is_expanded:
                    traverse(n.children, depth + 1)

        traverse(self.nodes)

    def _compute_live_command(self) -> str:
        cmd_parts = [self.base_command]

        total_checked = 0
        total_unchecked = 0

        def count_global_stats(n_list):
            nonlocal total_checked, total_unchecked
            for n in n_list:
                if n.is_dir:
                    count_global_stats(n.children)
                elif n.full_path:
                    if n.is_checked:
                        total_checked += 1
                    else:
                        total_unchecked += 1

        count_global_stats(self.nodes)

        # Check global uncheck states first
        if total_checked == 0 and total_unchecked > 0:
            cmd_parts.append('-i "*"')
            return " ".join(cmd_parts)

        elif total_unchecked >= 4 * total_checked and total_checked > 0:
            # Overwhelmingly unchecked (>80%) -> Inverse Global Strategy
            # Ignore everything, then explicitly add what is checked
            cmd_parts.append('-i "*"')

            def traverse_for_adds(n_list, current_path: Path):
                for n in n_list:
                    node_path = current_path / n.name
                    if n.check_state == 2:
                        # Fully checked directory or file
                        rel_path_str = str(node_path)
                        cmd_parts.append(f'-a "{rel_path_str}"')
                    elif n.check_state == 1 and n.is_dir:
                        # Partially checked, drill down
                        traverse_for_adds(n.children, node_path)

            traverse_for_adds(self.nodes, Path("."))
            return " ".join(cmd_parts)

        # For mostly checked trees, rely on exclusions (-i)
        excluded_exts = set()

        # Add 100% extension exclusions (partial extension exclusion proved too messy across directories)
        for ext in self.extensions:
            if self.get_ext_state(ext) == 0 and ext != "(none)":
                excluded_exts.add(ext)
                cmd_parts.append(f'-i "*{ext}"')

        def is_fully_covered(node) -> bool:
            if not node.is_dir:
                if not node.full_path:
                    return False
                my_ext = node.full_path.suffix or "(none)"
                # If it's globally excluded we don't need explicit -i for the file
                return my_ext in excluded_exts
            else:
                if not node.children:
                    return True
                return all(is_fully_covered(c) for c in node.children)

        def get_node_stats(n):
            if not n.is_dir:
                return (1, 0) if n.check_state == 2 else (0, 1)
            chk = unchk = 0
            for c in n.children:
                c_c, c_u = get_node_stats(c)
                chk += c_c
                unchk += c_u
            return chk, unchk

        # Traverse tree for directory/file exclusions with Directory Inverse Strategy
        def traverse_for_ignores(n_list, current_path: Path, mode="ignores"):
            for n in n_list:
                node_path = current_path / n.name

                if mode == "ignores":
                    if n.check_state == 0:
                        if not is_fully_covered(n):
                            # Fully unchecked directory or file that isn't already covered by extensions
                            rel_path_str = str(node_path)
                            cmd_parts.append(f'-i "{rel_path_str}"')
                    elif n.check_state == 1 and n.is_dir:
                        # Partially checked directory -> Directory Inverse Strategy
                        c, u = get_node_stats(n)
                        if u > c and u > 1:
                            cmd_parts.append(f'-i "{node_path}"')
                            traverse_for_ignores(n.children, node_path, mode="adds")
                        else:
                            traverse_for_ignores(n.children, node_path, mode="ignores")

                elif mode == "adds":
                    if n.check_state == 2:
                        cmd_parts.append(f'-a "{node_path}"')
                    elif n.check_state == 1 and n.is_dir:
                        traverse_for_ignores(n.children, node_path, mode="adds")

        traverse_for_ignores(self.nodes, Path("."))

        return " ".join(cmd_parts)

    def draw(self):
        self.stdscr.clear()
        height, width = self.stdscr.getmaxyx()

        header = f" Prompit [{self.current_view.upper()}] - [TAB] view | [SPACE] toggle | [A] all | [\u2190/\u2192] exp | [PgUp/PgDn] jump roots | [ENTER] OK "
        header = header.ljust(width)[:width]

        self.stdscr.attron(curses.A_REVERSE)
        try:
            self.stdscr.addstr(0, 0, header)
        except curses.error:
            pass
        self.stdscr.attroff(curses.A_REVERSE)

        if self.current_view == "tree":
            self.flatten()

            if self.cursor_idx < self.scroll_offset:
                self.scroll_offset = self.cursor_idx
            elif self.cursor_idx >= self.scroll_offset + height - 2:
                self.scroll_offset = self.cursor_idx - height + 3

            for i in range(height - 2):
                idx = self.scroll_offset + i
                if idx >= len(self.flat_list):
                    break

                node, depth = self.flat_list[idx]

                prefix = "  " * depth
                if node.is_dir:
                    exp = "v" if node.is_expanded else ">"
                    prefix += f"{exp} "
                else:
                    prefix += "  "

                state = node.check_state
                if state == 2:
                    check = "[x]"
                elif state == 1:
                    check = "[-]"
                else:
                    check = "[ ]"

                text = f"{prefix}{check} {node.name}"

                try:
                    if idx == self.cursor_idx:
                        self.stdscr.attron(curses.A_REVERSE)
                        self.stdscr.addstr(i + 1, 0, text.ljust(width)[:width])
                        self.stdscr.attroff(curses.A_REVERSE)
                    else:
                        self.stdscr.addstr(i + 1, 0, text[:width])
                except curses.error:
                    pass
        else:
            # Extensions view
            if self.ext_cursor_idx < self.ext_scroll_offset:
                self.ext_scroll_offset = self.ext_cursor_idx
            elif self.ext_cursor_idx >= self.ext_scroll_offset + height - 2:
                self.ext_scroll_offset = self.ext_cursor_idx - height + 3

            for i in range(height - 2):
                idx = self.ext_scroll_offset + i
                if idx >= len(self.extensions):
                    break

                ext = self.extensions[idx]
                state = self.get_ext_state(ext)
                if state == 2:
                    check = "[x]"
                elif state == 1:
                    check = "[-]"
                else:
                    check = "[ ]"

                text = f"  {check} {ext}"

                try:
                    if idx == self.ext_cursor_idx:
                        self.stdscr.attron(curses.A_REVERSE)
                        self.stdscr.addstr(i + 1, 0, text.ljust(width)[:width])
                        self.stdscr.attroff(curses.A_REVERSE)
                    else:
                        self.stdscr.addstr(i + 1, 0, text[:width])
                except curses.error:
                    pass

        # Render footer
        total_files = sum(n.selected_files for n in self.nodes)
        total_lines = sum(n.selected_lines for n in self.nodes)
        total_bytes = sum(n.selected_bytes for n in self.nodes)

        size_str = format_bytes(total_bytes)

        footer = f" Selected: {total_files} files, {total_lines:,} lines, {size_str} "
        # Calculate spacing to left-align cmd and right-align stats
        stats_str = footer

        live_cmd = self._compute_live_command()
        live_cmd_str = f" {live_cmd} "

        if len(live_cmd_str) + len(stats_str) > width:
            # Truncate command if it overflows
            allowed_len = width - len(stats_str)
            if allowed_len > 4:
                live_cmd_str = live_cmd_str[: allowed_len - 4] + "... "
            else:
                live_cmd_str = ""

        padding = width - len(live_cmd_str) - len(stats_str)
        footer = live_cmd_str + (" " * padding) + stats_str

        try:
            self.stdscr.attron(curses.A_REVERSE)
            self.stdscr.addstr(height - 1, 0, footer)
            self.stdscr.attroff(curses.A_REVERSE)
        except curses.error:
            pass

        self.stdscr.refresh()

    def run(self):
        curses.curs_set(0)
        while True:
            self.draw()
            try:
                c = self.stdscr.getch()
            except KeyboardInterrupt:
                break

            if c == 9:  # TAB
                self.current_view = "extensions" if self.current_view == "tree" else "tree"
            elif c == curses.KEY_UP or c == ord("k"):
                if self.current_view == "tree":
                    self.cursor_idx = max(0, self.cursor_idx - 1)
                else:
                    self.ext_cursor_idx = max(0, self.ext_cursor_idx - 1)
            elif c == curses.KEY_DOWN or c == ord("j"):
                if self.current_view == "tree":
                    self.cursor_idx = min(len(self.flat_list) - 1, self.cursor_idx + 1)
                else:
                    self.ext_cursor_idx = min(len(self.extensions) - 1, self.ext_cursor_idx + 1)
            elif c == curses.KEY_PPAGE or c == ord("K"):
                if self.current_view == "tree":
                    for i in range(self.cursor_idx - 1, -1, -1):
                        if self.flat_list[i][1] == 0:
                            self.cursor_idx = i
                            break
            elif c == curses.KEY_NPAGE or c == ord("J"):
                if self.current_view == "tree":
                    for i in range(self.cursor_idx + 1, len(self.flat_list)):
                        if self.flat_list[i][1] == 0:
                            self.cursor_idx = i
                            break
            elif c == ord("a") or c == ord("A"):
                if self.current_view == "tree":
                    # Determine global state: if any root is not fully checked, check all. Else uncheck all.
                    all_checked = all(n.check_state == 2 for n in self.nodes)
                    new_state = not all_checked
                    for n in self.nodes:
                        n.toggle_check(new_state)
                elif self.current_view == "extensions":
                    all_checked = all(self.get_ext_state(ext) == 2 for ext in self.extensions)
                    new_state = not all_checked
                    for n in self.nodes:
                        for ext in self.extensions:
                            n.toggle_extension(ext, new_state)
            elif c == ord(" "):
                if self.current_view == "tree" and self.flat_list:
                    node, _ = self.flat_list[self.cursor_idx]
                    new_state = node.check_state != 2
                    node.toggle_check(new_state)
                elif self.current_view == "extensions" and self.extensions:
                    ext = self.extensions[self.ext_cursor_idx]
                    new_state = self.get_ext_state(ext) != 2
                    for n in self.nodes:
                        n.toggle_extension(ext, new_state)
            elif c == curses.KEY_RIGHT and self.current_view == "tree":
                if self.flat_list:
                    node, _ = self.flat_list[self.cursor_idx]
                    if node.is_dir:
                        node.is_expanded = True
            elif c == curses.KEY_LEFT and self.current_view == "tree":
                if self.flat_list:
                    node, _ = self.flat_list[self.cursor_idx]
                    if node.is_dir:
                        node.is_expanded = False
            elif c == 10 or c == 13:  # ENTER
                self.confirmed = True
                break
            elif c == ord("q") or c == 27:  # q or ESC
                break
            elif c == curses.KEY_RESIZE:
                continue

        return self.confirmed


def get_selected_files(nodes: List[Node]) -> List[Path]:
    res = []

    def traverse(n_list):
        for n in n_list:
            if n.is_dir:
                traverse(n.children)
            elif n.check_state == 2 and n.full_path:
                res.append(n.full_path)

    traverse(nodes)
    return res


def run_tui(
    files: List[Path],
    base_dir: Path,
    pre_selected_files: Optional[set[Path]] = None,
    base_command: str = "prompit",
) -> Optional[Tuple[List[Path], str]]:
    if not files:
        return None

    nodes = build_tree(files, base_dir, pre_selected_files=pre_selected_files)

    def wrapper(stdscr):
        app = TreeApp(stdscr, nodes, base_dir, base_command)
        confirmed = app.run()
        if confirmed:
            return get_selected_files(nodes), app._compute_live_command()
        return None

    return curses.wrapper(wrapper)
