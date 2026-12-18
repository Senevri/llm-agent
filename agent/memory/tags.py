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
                 inner_open_delim="</",
                 inner_close_delim=">",
                 sep="\n",
                 tag_prefix="\n"):
        self.open_delim = open_delim
        self.close_delim = close_delim
        self.inner_open_delim = inner_open_delim  # e.g., '</'
        self.inner_close_delim = inner_close_delim  # e.g., '>'
        self.sep = sep
        self.tag_prefix = tag_prefix

    def generate(self, name: str, value: Optional[str] = None, **kwargs) -> str:
        """Generate a tag with args and kwargs, and optional inner text value."""
        arg_str = ""
        if kwargs:
            pairs = []
            for k, v in kwargs.items():
                v_esc = str(v).replace('"', '\\"')
                pairs.append(f'{k}="{v_esc}"')
            arg_str = ':' + ' '.join(pairs)
        
        if value is not None:
            closing = f"{self.inner_open_delim}{name}{self.inner_close_delim}"
            return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{self.close_delim}{value}{closing}"
        else:
            return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{self.close_delim}"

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
        """Parse tags from a string. Malformed tags (no matching </name>) are ignored."""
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
            
            # Skip closing tags like </name>
            if header.startswith("</"):
                pos = end + 1
                continue
            
            # Parse name and args from header
            if ":" in header:
                name, args_part = header.split(":", 1)
            else:
                name, args_part = header, ""
            name = name.strip()
            if not name:
                pos = end + 1
                continue
            
            # Parse args using regex-based parser
            args = self._parse_args(args_part)
            
            # Find inner closing tag </name> after the >
            # This ensures the tag name matches the closing tag
            # The full closing tag is: inner_open_delim + name + inner_close_delim
            # Which with defaults gives: '</' + name + '>' = '</name>'
            close_tag = self.inner_open_delim + name + self.inner_close_delim
            inner_open = text.find(close_tag, end + 1)
            if inner_open == -1:
                # No matching closing tag - malformed, skip
                pos = end + 1
                continue
            
            # Extract value between > and </name>
            value = text[end + 1: inner_open].strip()
            
            tags.append(Tag(name=name, args=args, value=value))
            
            # Advance past this closing tag to find next
            pos = inner_open + len(close_tag)  # past </name>
        
        return tags
