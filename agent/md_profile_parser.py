import re
import json
from typing import Any, Dict, List, Optional


class LooseMarkdownParser:
    def __init__(self):
        # Matches "# Header", "## Subheader:", etc.
        self.header_re = re.compile(r"^(#{1,6})\s+(.+?):?\s*$")
        # Matches "- Key: Value" or "* Key: Value"
        self.kv_bullet_re = re.compile(r"^[-*+]\s+([A-Za-z0-9 _-]+):\s*(.+)$")
        # Matches plain "- Item" or "* Item"
        self.bullet_re = re.compile(r"^[-*+]\s+(.+)$")

    @staticmethod
    def _normalize_key(raw_key: str) -> str:
        """Converts 'Working Style' or 'Updates:' -> 'working_style', 'updates'."""
        cleaned = raw_key.strip().rstrip(":").lower()
        return re.sub(r"[\s\-]+", "_", cleaned)

    @staticmethod
    def _clean_value(raw_val: str) -> str:
        """Strips trailing commas and surrounding whitespace."""
        return raw_val.strip().rstrip(",").strip()

    def _parse_tags(self, raw_tags: str) -> List[str]:
        """Handles '#roguelike, #game, #C' or 'windows, linux' -> ['roguelike', 'game', 'c']."""
        cleaned = self._clean_value(raw_tags)
        # Split on commas or whitespace if no commas are present
        parts = cleaned.split(",") if "," in cleaned else cleaned.split()
        tags = []
        for p in parts:
            tag = p.strip().lstrip("#").rstrip(",").lower()
            if tag:
                tags.append(tag)
        return tags

    def parse(self, md_text: str) -> Dict[str, Any]:
        """
        Automatically detects whether the input is a single 'profile_entry' block
        or a full multi-section user profile.
        """
        sections = self._parse_tree(md_text)

        # Heuristic: If the top-level document only has a 'facts' section containing
        # structured metadata keys (statement/category/tags), format as `profile_entry`.
        if list(sections.keys()) == ["facts"] and isinstance(sections["facts"], dict):
            return {"profile_entry": sections["facts"]}

        return sections

    def _parse_tree(self, md_text: str) -> Dict[str, Any]:
        lines = md_text.splitlines()
        root: Dict[str, Any] = {}

        current_h1: Optional[str] = None
        current_h2: Optional[str] = None
        buffer: List[str] = []

        def flush_buffer():
            nonlocal buffer
            if not buffer:
                return

            target = self._get_target_container(root, current_h1, current_h2)
            self._ingest_lines(target, buffer)
            buffer = []

        for line in lines:
            header_match = self.header_re.match(line.strip())
            if header_match:
                flush_buffer()
                level = len(header_match.group(1))
                title = header_match.group(2).strip()

                if level == 1:
                    current_h1 = self._normalize_key(title)
                    current_h2 = None
                    root.setdefault(current_h1, None)
                elif level >= 2:
                    if current_h1 is None:
                        current_h1 = "default"
                        root.setdefault(current_h1, {})
                    current_h2 = title
                    # Ensure parent H1 is a dict so it can hold H2 subsections
                    if root[current_h1] is None:
                        root[current_h1] = {}
                    elif isinstance(root[current_h1], list):
                        root[current_h1] = {"items": root[current_h1]}
            else:
                buffer.append(line)

        flush_buffer()
        return self._post_process(root)

    def _get_target_container(
        self, root: Dict[str, Any], h1: Optional[str], h2: Optional[str]
    ) -> Dict[str, Any]:
        """Returns a temporary staging dict for the current section."""
        if h1 is None:
            h1 = "root"
            root.setdefault(h1, {})

        if h2 is None:
            if root[h1] is None:
                root[h1] = {}
            return root[h1]

        # Handle H2 subsections (e.g., "## Project: Project One" or "## Updates:")
        norm_h2 = self._normalize_key(h2)
        if norm_h2 == "updates":
            root[h1].setdefault("updates", [])
            entry: Dict[str, Any] = {}
            root[h1]["updates"].append(entry)
            return entry

        # Handle "## Project: Project One" -> {"projects": [{"name": "Project One", ...}]}
        if ":" in h2:
            prefix, name = h2.split(":", 1)
            collection_key = self._normalize_key(prefix) + "s"
            root[h1].setdefault(collection_key, [])
            entry = {"name": name.strip()}
            root[h1][collection_key].append(entry)
            return entry

        root[h1].setdefault(norm_h2, {})
        return root[h1][norm_h2]

    def _ingest_lines(self, container: Dict[str, Any], lines: List[str]):
        """Parses a block of lines into key-values, a list, or multi-paragraph text."""
        non_empty = [l.strip() for l in lines if l.strip()]
        if not non_empty:
            return

        kv_pairs: Dict[str, Any] = {}
        bullet_items: List[str] = []
        prose_lines: List[str] = []

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if prose_lines and prose_lines[-1] != "":
                    prose_lines.append("")
                continue

            kv_match = self.kv_bullet_re.match(stripped)
            bullet_match = self.bullet_re.match(stripped)

            if kv_match:
                key = self._normalize_key(kv_match.group(1))
                val = self._clean_value(kv_match.group(2))
                if key == "tags":
                    kv_pairs[key] = self._parse_tags(val)
                else:
                    kv_pairs[key] = val
            elif bullet_match:
                bullet_items.append(self._clean_value(bullet_match.group(1)))
            else:
                prose_lines.append(stripped)

        # Populate container based on what was found
        if kv_pairs:
            container.update(kv_pairs)
        if bullet_items:
            container["_list"] = bullet_items
        if prose_lines:
            # Reconstruct paragraphs separated by double newlines
            text = "\n".join(prose_lines).strip()
            text = re.sub(r"\n{3,}", "\n\n", text)
            container["_text"] = text

    def _post_process(self, node: Any) -> Any:
        """Unwraps staging markers ('_list', '_text') into clean JSON structures."""
        if isinstance(node, list):
            return [self._post_process(item) for item in node]

        if isinstance(node, dict):
            # If a section ONLY contained a bullet list, collapse dict into that list
            if list(node.keys()) == ["_list"]:
                return node["_list"]
            # If a section ONLY contained prose, collapse dict into a string
            if list(node.keys()) == ["_text"]:
                return node["_text"]
            # Rename '_text' to 'description' when paired with other fields (like Project name)
            if "_text" in node:
                node["description"] = node.pop("_text")
            if "_list" in node:
                node["items"] = node.pop("_list")

            return {k: self._post_process(v) for k, v in node.items()}

        return node