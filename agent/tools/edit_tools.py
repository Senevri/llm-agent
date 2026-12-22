"""
edit_tools.py — Agentic in-memory file editing toolkit.

Concept
-------
Files exist in RAM until explicitly saved. The LLM can:
  - Load or create files in memory
  - Read arbitrary line segments
  - Search and replace literal text
  - Apply line-based edits
  - Inspect diffs and discard changes
  - Save the in-memory state to disk

Changes are tracked. Nothing touches the target file until save_file.
"""

from __future__ import annotations

import sys
from pathlib import Path


SOURCE_DIR = Path(__file__).resolve().parent.parent.resolve()
if SOURCE_DIR not in sys.path or Path("/agent") not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))


from tools import WORKSPACE_DIR
from custom_logger import setup_logging

logger = setup_logging(__name__, level="WARNING", colors=True)


import re
import traceback as tb_mod
from dataclasses import dataclass, field

from typing import Optional

from git_backup import git_backup


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class EditOp:
    """An atomic edit recorded in the edit log."""
    op: str          # 'replace', 'insert_after', 'delete', 'append'
    target_line: int  # 1-indexed line number (relevant for replace/delete/insert)
    old_lines: list[str] | None
    new_lines: list[str]

    def summary(self) -> str:
        if self.op == "replace":
            if self.old_lines:
                return f"Replace lines {self.target_line}–{self.target_line + len(self.old_lines) - 1}: {len(self.new_lines)} new line(s)"
        elif self.op == "insert_after":
            return f"Insert after line {self.target_line}: {len(self.new_lines)} line(s)"
        elif self.op == "delete":
            if self.old_lines:
                return f"Delete lines {self.target_line}–{self.target_line + len(self.old_lines) - 1}"
        elif self.op == "append":
            return f"Append: {len(self.new_lines)} line(s)"
        return f"{self.op}: {len(self.new_lines)} new line(s)"


@dataclass
class InMemoryFile:
    """A file that lives in RAM until saved."""

    path: str                        # filesystem path (string)
    lines: list[str] = field(default_factory=list)   # raw text, one element per line (no trailing \n)
    original_lines: list[str] | None = None  # snapshot at load time for diff tracking
    edit_log: list[EditOp] = field(default_factory=list)
    _dirty: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, path: str) -> InMemoryFile:
        """Load file contents from disk."""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"[edit_tools] {path} does not exist")
        raw = p.read_text(encoding="utf-8")
        lines = raw.splitlines() if raw else []
        return cls(
            path=str(p.resolve()),
            lines=lines,
            original_lines=list(lines),
        )

    @classmethod
    def create(cls, path: str) -> InMemoryFile:
        """Create a new empty in-memory file."""
        return cls(path=str(Path(path).resolve()))

    # ------------------------------------------------------------------
    # Reading segments
    # ------------------------------------------------------------------

    def read_lines(self, start: int = 1, end: int | None = None) -> list[str]:
        """Read lines by 1-indexed range. *end* is inclusive."""
        if not self.lines:
            return []
        s = max(0, start - 1)          # convert to 0-indexed
        e = len(self.lines) if end is None else min(len(self.lines), end)
        return list(self.lines[s:e])

    def read_segment_description(self, pattern: str, context_lines: int = 5) -> str:
        """Read lines around the *first* occurrence of *pattern* (case-insensitive)."""
        for i, line in enumerate(self.lines):
            if pattern.lower() in line.lower():
                lo = max(0, i - context_lines)
                hi = min(len(self.lines), i + context_lines + 1)
                snippet = "\n".join(f"{j + 1}: {self.lines[j]}" for j in range(lo, hi))
                return f"Context around '{pattern}' (lines {lo+1}–{hi}):\n{snippet}"
        return f"[edit_tools] Pattern '{pattern}' not found."

    def read_all(self) -> str:
        """Return the entire file content."""
        return "\n".join(self.lines) if self.lines else ""

    def line_count(self) -> int:
        return len(self.lines)

    # ------------------------------------------------------------------
    # Editing (in-memory only)
    # ------------------------------------------------------------------



    def replace_lines(
        self,
        start: int,
        end: int | None = None,
        replacement: str | list[str] = "",
    ) -> EditOp:
        """Replace lines *start*–*end* (1-indexed, inclusive) with new text."""
        def _line_range_check(start, end):
            if start < 1:
                raise ValueError("start must be >= 1")
            if end is not None and end < start:
                raise ValueError("end must be >= start")

        _line_range_check(start, end)
        s_idx = max(0, start - 1)
        e_idx = len(self.lines) if end is None else min(len(self.lines), end)
        old_slice = list(self.lines[s_idx:e_idx])

        if isinstance(replacement, str):
            new = replacement.splitlines()
        else:
            new = list(replacement)

        # Handle single-line text without trailing newline in representation
        if not new and replacement == "":
            new = [""]

        self.lines[s_idx:e_idx] = new
        op = EditOp(op="replace", target_line=start, old_lines=old_slice or None, new_lines=new)
        self.edit_log.append(op)
        self._dirty = True
        return op

    def insert_after(self, after_line: int, text: str | list[str]) -> EditOp:
        """Insert *text* after line *after_line* (1-indexed)."""
        if after_line < 0 or after_line > len(self.lines):
            raise ValueError(
                f"after_line must be between 0 and {len(self.lines)}"
            )
        idx = after_line            # 0-indexed position to insert at
        if isinstance(text, str):
            new = text.splitlines()
        else:
            new = list(text)

        self.lines[idx:idx] = new
        op = EditOp(op="insert_after", target_line=after_line, old_lines=None, new_lines=new)
        self.edit_log.append(op)
        self._dirty = True
        return op

    def delete_lines(self, start: int, end: int | None = None) -> EditOp:
        """Delete lines *start*–*end* (1-indexed, inclusive).

        If *end* is omitted, deletes only *start*.
        """
        if end is None:
            end = start

        if start < 1 or start > len(self.lines):
            raise ValueError(f"start must be between 1 and {len(self.lines)}")
        if end < start:
            raise ValueError("end must be >= start")

        s_idx = start - 1
        e_idx = min(len(self.lines), end)
        old_slice = list(self.lines[s_idx:e_idx])

        del self.lines[s_idx:e_idx]

        op = EditOp(
            op="delete",
            target_line=start,
            old_lines=old_slice,
            new_lines=[],
        )
        self.edit_log.append(op)
        self._dirty = True
        return op


    def append(self, text: str | list[str]) -> EditOp:
        """Append *text* to the end of the file."""
        if isinstance(text, str):
            new = text.splitlines()
        else:
            new = list(text)

        self.lines.extend(new)
        op = EditOp(op="append", target_line=0, old_lines=None, new_lines=new)
        self.edit_log.append(op)
        self._dirty = True
        return op

    def search_text(
        self,
        pattern: str,
        case_sensitive: bool = True,
        max_results: int = 100,
    ) -> tuple[int, int, list[tuple[int, str, int]]]:
        """Search the buffer for literal text.

        Args:
            pattern (string): Literal text to find. Must not be empty.
            case_sensitive (boolean): Whether matching respects case.
            max_results (integer): Maximum matching lines returned.

        Returns:
            tuple: Total occurrences and (line number, line content, count)
            entries for matching lines.
        """
        if not pattern:
            raise ValueError("Search pattern cannot be empty.")
        if max_results < 0:
            raise ValueError("max_results cannot be negative.")

        needle = pattern if case_sensitive else pattern.casefold()
        results = []
        total = 0
        matching_lines=0

        for line_no, line in enumerate(self.lines, 1):
            haystack = line if case_sensitive else line.casefold()
            count = 0
            pos = 0

            while True:
                pos = haystack.find(needle, pos)
                if pos < 0:
                    break
                count += 1
                pos += len(needle)

            if count:
                matching_lines += 1
                total += count
                if len(results) < max_results:
                    results.append((line_no, line, count))

        return total, matching_lines, results

    def replace_text(
        self,
        pattern: str,
        replacement: str,
        case_sensitive: bool = True,
        replace_all: bool = True,
    ) -> tuple[int, list[int]]:
        """Replace literal text occurrences in the in-memory buffer.

        Args:
            pattern (string): Literal text to find. Must not be empty.
            replacement (string): Replacement text.
            case_sensitive (boolean): Whether matching respects case.
            replace_all (boolean): Replace every occurrence, or only the first.

        Returns:
            tuple: Number of replacements and affected 1-indexed line numbers.
        """

        if not pattern:
            raise ValueError("Search pattern cannot be empty.")

        flags = 0 if case_sensitive else re.IGNORECASE
        compiled = re.compile(re.escape(pattern), flags)

        old_slice: list[str] = []
        new_slice: list[str] = []
        affected: list[int] = []
        total = 0
        remaining = None if replace_all else 1

        for index, line in enumerate(self.lines):
            if remaining == 0:
                break
            limit = 0 if remaining is None else remaining
            new_line, count = compiled.subn(
                lambda _match: replacement,
                line,
                count=limit,
            )
            if count:
                old_slice.append(line)
                new_slice.append(new_line)
                self.lines[index] = new_line
                total += count
                affected.append(index + 1)
                if remaining is not None:
                    remaining -= count

        if total:
            self.edit_log.append(EditOp(
                op="replace",
                target_line=affected[0],
                old_lines=old_slice,
                new_lines=new_slice,
            ))
            self._dirty = True

        return total, affected


    # ------------------------------------------------------------------
    # Diff & status helpers
    # ------------------------------------------------------------------

    def diff(self) -> str:
        """Return a unified-diff view between original and current."""
        import difflib

        original = self.original_lines if self.original_lines is not None else []
        if original == self.lines:
            return "[edit_tools] No differences from original."

        return "\n".join(difflib.unified_diff(
            original,
            self.lines,
            fromfile="original",
            tofile="current",
            lineterm="",
        ))

    def is_dirty(self) -> bool:
        return self._dirty or (
            self.original_lines is not None
            and self.lines != self.original_lines
        )



    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    @git_backup
    def save(self, path: str | None = None) -> str:
        """Write in-memory lines to disk."""
        target = Path(path) if path else Path(self.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(self.lines) + "\n" if self.lines else "", encoding="utf-8")
        self._dirty = False
        self.original_lines = list(self.lines)  # snapshot after save
        return f"[edit_tools] Saved {self.line_count()} lines to {target}"

    def discard(self) -> str:
        """Discard all edits, restoring the original."""
        if self.original_lines is None:
            self.lines = []
        else:
            self.lines = list(self.original_lines)

        self.edit_log.clear()
        self._dirty = False
        return "[edit_tools] Edits discarded; buffer restored."

    def reset(self) -> str:
        """Forget all edits (including the save point)."""
        self.lines = []
        self.original_lines = None
        self.edit_log.clear()
        self._dirty = False
        return "[edit_tools] File memory cleared."

# ---------------------------------------------------------------------------
# Tool registry (for the agentic dispatcher)
# ---------------------------------------------------------------------------

OPEN_BUFFERS: dict = {}

TOOL_SCHEMAS = {
    "create_file": {
        "name": "create_file",
        "description": (
            "Create a new empty in-memory file at *path*. "
            "No disk I/O until `save_file` is called."
        ),
        "parameters": {
            "path": {"type": "string", "description": "Path where the new file will be saved."},
            #"content": {"type": ["string", "null"], "description": "Optional initial content for the new file. If omitted, starts empty."}
        },
    },
    "read_all_lines": {
        "name": "read_all_lines",
        "description": (
            "Return all lines of the currently loaded in-memory file as a single string."
        ),
        "parameters": {},
    },
    "read_line_range": {
        "name": "read_line_range",
        "description": (
            "Read a specific range of lines (1-indexed, inclusive). "
            "Useful for examining function bodies, imports, etc."
        ),
        "parameters": {
            "start": {"type": "integer", "description": "Start line (inclusive)."},
            "end": {"type": "integer", "description": "End line (inclusive). If omitted, reads to end of file."},
        },
    },
    "read_around_pattern": {
        "name": "read_around_pattern",
        "description": (
            "Find the first occurrence of *pattern* (case-insensitive) and return "
            "context lines around it. Useful for locating specific code sections."
        ),
        "parameters": {
            "pattern": {"type": "string", "description": "Text to search for in any line."},
            "context_lines": {"type": "integer", "description": "Number of lines before and after the match (default 5)."},
        },
    },
    "replace_lines": {
        "name": "replace_lines",
        "description": (
            "Replace lines *start*–*end* (1-indexed, inclusive) with new text. "
            "Changes are in-memory only until `save_file`."
        ),
        "parameters": {
            "start": {"type": "integer", "description": "First line to replace (inclusive)."},
            "end": {"type": "integer", "description": "Last line to replace (inclusive). If omitted, replaces from *start* to end."},
            "replacement": {"type": "string", "description": "Text to insert in place of the old lines. Use \\n for line breaks."},
        },
    },
    "insert_after_line": {
        "name": "insert_after_line",
        "description": (
            "Insert *text* after a given 1-indexed line number. "
            "Useful for adding new functions or imports."
        ),
        "parameters": {
            "after_line": {"type": "integer", "description": "Line number after which to insert."},
            "text": {"type": "string", "description": "Text to insert. Use \\n for line breaks."},
        },
    },
    "delete_lines": {
        "name": "delete_lines",
        "description": (
            "Delete lines *start*–*end* (1-indexed, inclusive). "
            "Changes are in-memory only until `save_file`."
        ),
        "parameters": {
            "start": {"type": "integer", "description": "First line to delete."},
            "end": {"type": "integer | null", "description": "Last line to delete. If omitted, deletes a single line."},
        },
    },
    "append_text": {
        "name": "append_text",
        "description": (
            "Append *text* to the end of the in-memory file."
        ),
        "parameters": {
            "text": {"type": "string", "description": "Text to append. Use \\n for line breaks."},
        },
    },
    "save_file": {
        "name": "save_file",
        "description": (
            "Write the current in-memory file contents to disk. "
            "If a *path* is provided, saves to that path; otherwise overwrites the originally loaded file."
        ),
        "parameters": {
            "path": {"type": "string | null", "description": "Optional destination path. If omitted, overwrites the original."},
        },
    },
    "diff_file": {
        "name": "diff_file",
        "description": (
            "Show a diff between the loaded/created state and the current in-memory version."
        ),
        "parameters": {},
    },
    "discard_edits": {
        "name": "discard_edits",
        "description": (
            "Discard all edits and restore the file to its originally loaded state."
        ),
        "parameters": {},
    },
    "line_count": {
        "name": "line_count",
        "description": "Return the number of lines in the current in-memory file.",
        "parameters": {},
    },
    # "evaluate_code": {
    #     "name": "evaluate_code",
    #     "description": (
    #         "Safely evaluate a Python code snippet. "
    #         "Returns success status, output/result, and any error message."
    #     ),
    #     "parameters": {
    #         "source": {"type": "string", "description": "Python source code to evaluate."},
    #     },
    # },
}

def _display_path(path: str | Path) -> str:
    p = Path(path)
    try:
        return str(p.resolve().relative_to(Path(WORKSPACE_DIR).resolve()))
    except ValueError:
        return p.name

def _backup_path(path: Path):
    return f".{path.name}.bak"


def _save_backup(mem):
    """Crash insurance: persist the *edited buffer* to a hidden .bak.

    NOT an official save: buffer stays _dirty, original_lines untouched,
    so diff()/discard() keep measuring against the real on-disk file.
    Cleanup happens in _save_file once the buffer graduates to the real path.
    """
    path = Path(mem.path).resolve()
    bak = path.with_name(_backup_path(path))

    bak.parent.mkdir(parents=True, exist_ok=True)

    nl = "\n"
    bak.write_text(
        nl.join(mem.lines) + nl if mem.lines else "",
        encoding="utf-8",
    )
    logger.info("[edit_tools] Backup of unsaved buffer -> %s", bak)


_CLIPBOARD: list[str] = []          # module-level, or stash inside tool_implementations()


def tool_implementations() -> dict:
    """ !!!! FFFFFF """

    @git_backup
    def _open_file(path: str) -> str:
        """Load a file from disk into in-memory storage.
        All subsequent edits happen in RAM until `save_file` is called.

        Args:
            path (string): Absolute or relative path to the file.
        """

        mem = OPEN_BUFFERS.get(str(Path(path).resolve()))
        if mem is None:
            mem = InMemoryFile.load(path)
            OPEN_BUFFERS[mem.path] = mem

        OPEN_BUFFERS["_current"] = mem
        warn = ""
        _p = Path(mem.path).resolve()
        bak = _p.with_name(_backup_path(_p))
        # Orphan .bak with a NEWER mtime than the file = unsaved work from a
        # crashed session made after this file's last save. Surface it as an
        # invariant; don't trust folklore or let "stale-looking" backups get rm'd.
        if bak.is_file() and bak.stat().st_mtime > _p.stat().st_mtime:
            warn = (f"{chr(10)}[edit_tools] WARNING: newer unsaved buffer in {bak.name}"
                    f" (bak mtime > file mtime); diff before trusting either.")

        return f"[edit_tools] Loaded {_display_path(mem.path)} ({mem.line_count()} lines){warn}"

    def _create_file(path: str, content: str | None = None) -> str:
        out_msg = f"[edit_tools] Created empty file at {path}"

        mem = OPEN_BUFFERS.get(str(Path(path).resolve()))

        if mem is None:
            mem = InMemoryFile.create(path)
            OPEN_BUFFERS[mem.path] = mem
        else:
            rel = _display_path(mem.path)
            out_msg = f"[edit_tools] File {rel} already open in memory"

        OPEN_BUFFERS["_current"] = mem
        if content:
            mem.append(content)
        return out_msg

    def _list_open_files() -> str:
        """List opened files"""
        if not OPEN_BUFFERS:
            return "[edit_tools] No files open."

        lines = []
        for key, mem in OPEN_BUFFERS.items():
            if key == "_current":
                continue

            current = " (active)" if OPEN_BUFFERS.get("_current") is mem else ""
            dirty = " *" if mem.is_dirty() else ""
            lines.append(
                f"{_display_path(mem.path)}{current}{dirty} ({mem.line_count()} lines)"
            )

        return "\n".join(lines)

    def _read_all_lines() -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded. Use `open_file` or `create_file` first."
        return mem.read_all() or "[edit_tools] File is empty."

    def _read_line_range(start: int, end: int | None = None) -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        lines = mem.read_lines(start, end)
        numbered = "\n".join(f"{i + start}: {l}" for i, l in enumerate(lines))
        return f"[Lines {start}–{end or '*'}]\n{numbered}"
    # Sugar
    _read_line_range.__tool_aliases__ = {
        "start": "start_line",
        "end": "end_line"
    }

    def _read_around_pattern(pattern: str, context_lines: int = 5) -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        return mem.read_segment_description(pattern, context_lines)

    def _search_text(
        pattern: str,
        case_sensitive: bool = True,
        max_results: int = 100,
    ) -> str:
        """Search the active in-memory file for literal text.

        Args:
            pattern (string): Text to search for.
            case_sensitive (boolean): Whether matching respects case.
            max_results (integer): Maximum matching lines to return (default 100).

        Returns:
            Search results with total occurrence count and matching line numbers.
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."

        total, matching_lines, matches = mem.search_text(
            pattern, case_sensitive, max_results
        )

        if not total:
            return f"[edit_tools] No matches for {pattern!r}."

        output = [
            f"[edit_tools] Found {total} occurrence(s) "
            f"across {matching_lines} line(s)."
        ]

        for line_no, line, count in matches:
            output.append(f"{line_no} ({count} match(es)): {line}")

        if len(matches) < matching_lines:
            output.append(
                f"[edit_tools] Showing {len(matches)} of "
                f"{matching_lines} matching lines."
            )

        return "\n".join(output)

    def _replace_text(
        pattern: str,
        replacement: str,
        case_sensitive: bool = True,
        replace_all: bool = True,
    ) -> str:
        """Replace literal text in the active in-memory file.

        Args:
            pattern (string): Literal text to find.
            replacement (string): Text to insert in its place.
            case_sensitive (boolean): Whether matching respects case.
            replace_all (boolean): Replace all occurrences, or only the first.

        Returns:
            Number of replacements and affected line numbers.
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."

        count, affected = mem.replace_text(
            pattern, replacement, case_sensitive, replace_all
        )

        if not count:
            return f"[edit_tools] No matches for {pattern!r}; buffer unchanged."

        _save_backup(mem)

        return (
            f"[edit_tools] Replaced {count} occurrence(s) on "
            f"{len(affected)} line(s): {affected}"
        )


    def _replace_lines(start: int, end: int | None, replacement: str) -> str:

        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        op = mem.replace_lines(start, end, replacement)
        _save_backup(mem)
        return f"[edit_tools] {op.summary()}"

    _replace_lines.__tool_aliases__ = {
        "start": "start_line",
        "end": "end_line"
    }

    def _insert_after_line(after_line: int, text: str) -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        op = mem.insert_after(after_line, text)
        _save_backup(mem)
        return f"[edit_tools] {op.summary()}"

    def _delete_lines(start: int, end: int | None = None) -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        op = mem.delete_lines(start, end)
        _save_backup(mem)
        return f"[edit_tools] {op.summary()}"

    _delete_lines.__tool_aliases__ = {
        "start": "start_line",
        "end": "end_line"
    }

    def _append_text(text: str) -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        op = mem.append(text)
        _save_backup(mem)
        return f"[edit_tools] {op.summary()}"

    def _save_file(path: str | None = None) -> str:
        if path:
            mem = OPEN_BUFFERS.get(str(Path(path).resolve()))
            if not mem:
                return f"[edit_tools] No buffer open at {path}."
        else:
            mem = OPEN_BUFFERS.get("_current")
            if not mem:
                return "[edit_tools] No file loaded."

        msg = mem.save(None)                       # save to the buffer's own stored path

        # clean up the crash-backup now that the buffer graduated to a real save
        bak = Path(mem.path).with_name(_backup_path(Path(mem.path)))
        if bak.is_file():
            bak.unlink(True)
        return msg

    def _diff_file() -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        return f"[Diff]\n{mem.diff()}"

    def _discard_edits() -> str:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        return mem.discard()

    def _line_count() -> int:
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return 0
        return mem.line_count()


    # ------------------------------------------------------------------
    # Clipboard + save-as (clipboard survives _current switches)
    # ------------------------------------------------------------------
    _CLIPBOARD: list[str] = []

    def _save_current_as(path: str) -> str:
        """Write the active in-memory buffer to a new path and re-register it there.

        Use this for save-as. save_file persists a buffer to its own stored
        path; save_current_as writes the active buffer somewhere new and
        re-keys the registry so subsequent saves land at the new path (a
        later pathless save_file would otherwise write back to the old path,
        since save() resets original_lines but leaves self.path unchanged).

        Args:
            path (string): Destination path for the buffer.
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        target = Path(path).resolve()
        old_key = mem.path
        msg = mem.save(str(target))
        # clear any crash-backup left at the OLD path before re-keying
        if old_key:
            old_bak = Path(old_key).with_name(_backup_path(Path(old_key)))
            if old_bak.is_file():
                old_bak.unlink(True)
        # re-key so a later pathless save_file lands at the new path
        mem.path = str(target)
        if old_key != str(target) and OPEN_BUFFERS.get(old_key) is mem:
            del OPEN_BUFFERS[old_key]
        OPEN_BUFFERS[str(target)] = mem
        OPEN_BUFFERS["_current"] = mem
        return msg

    def _copy_lines(start: int, end: Optional[int] = None) -> str:
        """Copy a range of lines from the active buffer into the clipboard.

        Args:
            start (integer): First line to copy (1-indexed, inclusive).
            end (integer): Last line to copy (inclusive). If omitted, copies to end of file.
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        lines = mem.read_lines(start, end)
        if not lines:
            return f"[edit_tools] Nothing to copy in range {start}–{end or '*'}."
        _CLIPBOARD.clear()
        _CLIPBOARD.extend(lines)
        return f"[edit_tools] Copied {len(lines)} line(s) to clipboard."

    def _paste_lines(after_line: int = 0) -> str:
        """Insert the clipboard contents into the active buffer after a given line.

        Args:
            after_line (integer): Line number after which to paste (0 = top of file).
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        if not _CLIPBOARD:
            return "[edit_tools] Clipboard is empty."
        op = mem.insert_after(after_line, list(_CLIPBOARD))
        _save_backup(mem)
        return f"[edit_tools] Pasted {len(_CLIPBOARD)} line(s) after line {after_line}."

    def _cut_lines(start: int, end: Optional[int] = None) -> str:
        """Copy a range of lines to the clipboard, then delete them from the active buffer.

        Args:
            start (integer): First line to cut (1-indexed, inclusive).
            end (integer): Last line to cut (inclusive). If omitted, cuts to end of file.
        """
        mem = OPEN_BUFFERS.get("_current")
        if not mem:
            return "[edit_tools] No file loaded."
        lines = mem.read_lines(start, end)
        if not lines:
            return f"[edit_tools] Nothing to cut in range {start}–{end or '*'}."
        _CLIPBOARD.clear()
        _CLIPBOARD.extend(lines)
        mem.delete_lines(start, end)
        _save_backup(mem)
        return f"[edit_tools] Cut {len(lines)} line(s) to clipboard."

    # def _evaluate_code(source: str) -> dict:
    #     return safe_eval_code(source)

    # Map names to implementations
    tool_impls = {
        "open_file": _open_file,
        "create_file": _create_file,
        "list_open_files": _list_open_files,
        "read_all_lines": _read_all_lines,
        "read_line_range": _read_line_range,
        "read_around_pattern": _read_around_pattern,
        "search_text": _search_text,
        "replace_text": _replace_text,
        "replace_lines": _replace_lines,
        "insert_after_line": _insert_after_line,
        "delete_lines": _delete_lines,
        "append_text": _append_text,
        "save_file": _save_file,
        "save_file_as": _save_current_as,
        "diff_file": _diff_file,
        "discard_edits": _discard_edits,
        "line_count": _line_count,
        "copy_lines": _copy_lines,
        "paste_lines": _paste_lines,
        "cut_lines": _cut_lines,
#        "evaluate_code": _evaluate_code,
    }

    return tool_impls


# Compat with existing code

tool_defs = {}
for k, v in TOOL_SCHEMAS.items():
    v.update({"name": f"edit_{v['name']}"})
    tool_defs[k] = v # Might be unnecessary if ref.

EDIT_TOOL_DEFINITIONS = [
        {"type": "function",
        "function": {**spec, "name": f"edit_{name}"}}
    for name, spec in TOOL_SCHEMAS.items()
]
tool_impls = tool_implementations()

EDIT_TOOL_MAP = {f"edit_{name}": impl for name, impl in tool_impls.items()}

# Using jinja creator
from tools.jinja_tool_creator import create_jinja_tool_definition

for key in tool_impls:
    if key not in TOOL_SCHEMAS.keys():
        EDIT_TOOL_DEFINITIONS.append(
            create_jinja_tool_definition(tool_impls[key], f"edit_{key}")
            )




# ---------------------------------------------------------------------------
# Quick CLI demo / self-test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import json, sys

    print("=" * 60)
    print("edit_tools.py — Self-test")
    print("=" * 60)

    # Create a test file on disk
    test_path = "test_edit_tools_demo.py"
    demo_code = '''"""Demo file for edit_tools self-test."""

import os
from pathlib import Path


def greet(name: str) -> str:
    return f"Hello, {name}!"


def add(a: int, b: int) -> int:
    return a + b


if __name__ == "__main__":
    print(greet("World"))
    print(add(2, 3))
'''
    Path(test_path).write_text(demo_code, encoding="utf-8")
    print(f"[setup] Created {test_path}")

    # Load into memory
    mem = InMemoryFile.load(test_path)
    print(f"\n[load] Loaded {mem.line_count()} lines")
    print(f"  First 3 lines:")
    for i, l in enumerate(mem.read_lines(1, 3)):
        print(f"    {i + 1}: {l}")

    # Edit: replace the greet function
    old_greet = mem.read_lines(7, 9)
    new_greet = 'def greet(name: str, shout: bool = False) -> str:\n    msg = f"Hello, {name}!"\n    return msg.upper() if shout else msg'
    op = mem.replace_lines(7, 9, new_greet)
    print(f"\n[edit] {op.summary()}")

    # Insert a new function after line 10
    insert_text = '''def multiply(a: float, b: float) -> float:
    return a * b'''
    op = mem.insert_after(10, insert_text)
    print(f"[edit] {op.summary()}")

    # # Evaluate the updated greet function
    # updated_greet = "\n".join(mem.read_lines(7, 9))
    # eval_result = safe_eval_code(updated_greet)
    # print(f"\n[eval] Parsed greet: success={eval_result['success']}")

    # # Now evaluate a call to it
    # eval_call = safe_eval_code('greet("test", shout=True)')
    # print(f"[eval] greet('test', shout=True): {eval_call}")

    # Diff
    print(f"\n[diff]\n{mem.diff()[:500]}")

    # Save
    save_msg = mem.save()
    print(f"\n{save_msg}")

    # Reload and verify
    mem2 = InMemoryFile.load(test_path)
    assert mem2.read_lines(7, 9) == new_greet.splitlines(), "Save+reload mismatch!"
    print("\n[verify] Save + reload passed ✓")

    # Clean up
    Path(test_path).unlink(missing_ok=True)
    print(f"\n[cleanup] Removed {test_path}")

    print("\n" + "=" * 60)
    print("All self-tests passed ✓")
    print("=" * 60)
