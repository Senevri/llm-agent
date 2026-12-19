import re
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Union

@dataclass
class Tag:
    name: str
    args: Dict[str, Any] = field(default_factory=dict)
    kwargs: Dict[str, Any] = field(default_factory=dict)
    value: Optional[str] = None

    def __repr__(self):
        return f"Tag(name={self.name!r}, args={self.args!r}, kwargs={self.kwargs!r}, value={self.value!r})"


class TagUtility:
    def __init__(self,
                 open_delim="<",
                 close_delim=">",
                 end_open_delim="</",
                 end_close_delim=">",
                 self_close_delim="/",
                 sep=":",
                 tag_prefix="\n"):
        self.open_delim = open_delim
        self.close_delim = close_delim
        self.end_open_delim = end_open_delim  # e.g., '</'
        self.end_close_delim = end_close_delim  # e.g., '>'
        self.self_close_delim = self_close_delim
        self.sep = sep
        self.tag_prefix = tag_prefix

    def generate(
            self,
            name: str,
            value: Optional[str] = None, self_close:bool = False, **kwargs,) -> str:
        """Generate a tag with args and kwargs, and optional inner text value."""
        arg_str = ""
        if kwargs:
            pairs = []
            for k, v in kwargs.items():
                v_esc = str(v).replace('"', '\\"')
                pairs.append(f'{k}="{v_esc}"')
            arg_str = ':' + ' '.join(pairs)

        if self_close or value is None:
            suffix = self.self_close_delim if self_close else ""
            return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{suffix}{self.close_delim}"

        closing = f"{self.inner_open_delim}{name}{self.inner_close_delim}"
        return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{self.close_delim}{value}{closing}"

    def _parse_args(self, args_part: str) -> Dict[str, str]:
        """Parse args string into dict, respecting quoted values.

        Handles format: key="value" or key='value' or key=value
        """
        args = {}
        if not args_part.strip():
            return args

        # Use regex to find key=value pairs, respecting quotes
        # Pattern: key followed by = and then a value (optionally quoted)
        pattern = r'(\w+)=(?:"([^"]*)"|\'([^\']*)\'|(\S+))'

        for match in re.finditer(pattern, args_part):
            k = match.group(1)
            # Group 2 is double-quoted, group 3 is single-quoted, group 4 is unquoted
            v = match.group(2) or match.group(3) or match.group(4)
            args[k] = v

        return args

    def parse(self, text: str) -> List[Tag]:
        """Parse tags from a string. Malformed tags (no matching </name>) are ignored.
         NO YOU STUPID IDIOT
        """
        tags = []
        pos = 0
        text_len = len(text)

        while pos < text_len:
            # Find next opening < from pos
            start = text.find(self.open_delim, pos)
            if start == -1:
                break

            # Find closing > after start
            end = text.find(self.close_delim, start + len(self.open_delim))
            if end == -1:
                pos = start + 1
                continue

            # Extract header (between < and >)
            header = text[start + len(self.open_delim): end]

            is_self_closing = bool(self.self_close_delim and header.endswith(self.self_close_delim))
            if is_self_closing:
                header = header[: -len(self.self_close_delim)].rstrip()

            # NO YOU FUCKING IDIOT that's it I'm leaving your code for others to look and mock.
            # Skip closing tags like </name>
            # if header.startswith("</"):
            if header.startswith(self.end_open_delim):
                pos = end + 1
                continue

            # LLM NO BAKA
            # Parse name and args from header
            # if ":" in header:
            #     name, args_part = header.split(":", 1)
            if self.sep in header:
                name, args_part = header.split(self.sep, 1)
            else:
                name, args_part = header, ""
            name = name.strip()
            if not name:
                pos = end + 1
                continue

            # Parse args using regex-based parser
            args = self._parse_args(args_part)
            if is_self_closing:
                tags.append(Tag(name=name, args=args, value=None))
                pos = end + len(self.close_delim)
                continue

            # Find inner closing tag </name> after the >
            # This ensures the tag name matches the closing tag
            # The full closing tag is: inner_open_delim + name + inner_close_delim
            # Which with defaults gives: '</' + name + '>' = '</name>'
            close_tag = self.end_open_delim + name + self.end_close_delim
            inner_open = text.find(close_tag, end + 1)
            # if inner_open == -1:
            #     # NO IT IS NOT MALFORMED YOU ASSHOLE
            #     # No matching closing tag - malformed, skip
            #     pos = end + 1
            #     continue
            # Advance past this closing tag to find next
            # pos = inner_open + len(close_tag)  # past </name>
            # ONLY IF ASDFASDFASDFASDFASDF

            if inner_open != -1:
                value = text[end + len(self.close_delim) : inner_open].strip()
                tags.append(Tag(name=name, args=args, value=value))
                pos = inner_open + len(close_tag)
            else:
                tags.append(Tag(name=name, args=args, value=None))
                pos = end + len(self.close_delim)

        return tags

#!blame gemini:
    def _find_tag_span(self, text: str, pos: int):
        """Return (kind, name, args_part, start, end, content_start, content_end, span_end) or None.

        kind is one of:
          - 'close_tag': stray closing delimiter like </name>
          - 'self_close': <name/> or <name:attrs/>
          - 'standalone': <name> with no matching closing tag
          - 'paired': <name>...</name>
        """
        open_len = len(self.open_delim)
        close_len = len(self.close_delim)

        start = text.find(self.open_delim, pos)
        if start == -1:
            return None

        end = text.find(self.close_delim, start + open_len)
        if end == -1:
            return None

        header = text[start + open_len : end]
        if header.startswith(self.end_open_delim):
            return ("close_tag", "", "", start, end + close_len, end + close_len, end + close_len, end + close_len)

        is_self_closing = bool(self.self_close_delim and header.endswith(self.self_close_delim))
        if is_self_closing:
            header = header[: -len(self.self_close_delim)].rstrip()

        sep = self.sep if self.sep in header else (":" if ":" in header else None)
        if sep:
            name, rest = header.split(sep, 1)
            args_part = sep + rest
        else:
            name, args_part = header, ""
        name = name.strip()
        if not name:
            return ("close_tag", "", "", start, end + close_len, end + close_len, end + close_len, end + close_len)

        content_start = end + close_len
        if is_self_closing:
            return ("self_close", name, args_part, start, content_start, content_start, content_start, content_start)

        close_tag = self.end_open_delim + name + self.end_close_delim
        inner_open = text.find(close_tag, content_start)
        if inner_open == -1:
            return ("standalone", name, args_part, start, content_start, content_start, content_start, content_start)

        return ("paired", name, args_part, start, content_start, content_start, inner_open, inner_open + len(close_tag))

    def _rewrite_tags(self, text: str, transform) -> str:
        """Walk spans in text; transform(kind, name, args_part, raw_tag, value) -> replacement or None."""
        out, pos = [], 0
        while True:
            span = self._find_tag_span(text, pos)
            if span is None:
                out.append(text[pos:])
                break

            kind, name, args_part, start, open_end, c_start, c_end, span_end = span
            out.append(text[pos:start])

            if kind == "close_tag":
                out.append(text[start:span_end])
            else:
                raw_tag = text[start:span_end]
                value = text[c_start:c_end] if kind == "paired" else None
                replacement = transform(kind, name, args_part, raw_tag, value)
                out.append(raw_tag if replacement is None else replacement)

            pos = span_end
        return "".join(out)

    def remove_tags(self, text: str, tag_names: Union[str, List[str]]) -> str:
        targets = {tag_names} if isinstance(tag_names, str) else set(tag_names)
        if not targets:
            return text
        return self._rewrite_tags(text, lambda kind, name, *_: "" if name in targets else None)

    def rename_tags(self, text: str, rename_map: Dict[str, str]) -> str:
        if not rename_map:
            return text

        def _rename(kind, name, args_part, _raw, value):
            new_name = rename_map.get(name)
            if new_name is None:
                return None
            head = f"{self.open_delim}{new_name}{args_part}"
            if kind == "self_close":
                return f"{head}{self.self_close_delim}{self.close_delim}"
            if kind == "standalone":
                return f"{head}{self.close_delim}"
            return f"{head}{self.close_delim}{value}{self.end_open_delim}{new_name}{self.end_close_delim}"

        return self._rewrite_tags(text, _rename)