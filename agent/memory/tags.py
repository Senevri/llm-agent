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
                 open_delim='<',
                 close_delim='>',
                 inner_open_delim='</',
                 inner_close_delim='>',
                 sep='\\n',
                 tag_prefix='\\n'):
        self.open_delim = open_delim
        self.close_delim = close_delim
        self.inner_open_delim = inner_open_delim
        self.inner_close_delim = inner_close_delim
        self.sep = sep
        self.tag_prefix = tag_prefix

    def generate(self, name: str, value: Optional[str] = None, **kwargs) -> str:
        arg_str = ""
        if kwargs:
            pairs = []
            for k, v in kwargs.items():
                v_esc = str(v).replace('"', '\\"')
                pairs.append(f'{k}="{v_esc}"')
            arg_str = f":{' '.join(pairs)}" # Using space because we use it in parse
        
        if value is not None:
            closing = f"{self.inner_open_delim}{name}{self.inner_close_delim}"
            return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{self.close_delim}{value}{closing}"
        else:
            return f"{self.tag_prefix}{self.open_delim}{name}{arg_str}{self.close_delim}"

    def parse(self, text: str) -> List[Tag]:
        tags = []
        idx = 0
        text_len = len(text)
        
        while idx < text_len:
            start_idx = text.find(self.open_delim, idx)
            if start_idx == -1:
                break
            
            end_idx = text.find(self.close_delim, start_idx + len(self.open_delim))
            if end_idx == -1:
                idx = start_idx + 1
                continue
                
            header = text[start_idx + len(self.open_delim) : end_idx]
            if ":" in header:
                name, args_part = header.split(":", 1)
            else:
                name, args_part = header, ""
            
            name = name.strip()
            if not name:
                idx = end_idx + 1
                continue

            args = {}
            if args_part.strip():
                pairs = args_part.strip().split()
                for pair in pairs:
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        k = k.strip()
                        v = v.strip()
                        if (v.startswith('\"') and v.endswith('\"')) or \
                           (v.startswith("'") and v.endswith("'")):
                            v = v[1:-1]
                        else:
                            v = v.replace('\\"', '"').replace("\\'", "'")
                        args[k] = v
            
            # Check for content <name>value</name>
            inner_tag_start = f"{self.inner_open_delim}{name}{self.inner_close_delim}"
            closing_start = text.find(inner_tag_start, end_idx)
            
            if closing_start != -1:
                value = text[end_idx + len(self.close_delim) : closing_start]
                idx = closing_start + len(inner_tag_start)
            else:
                value = None
                idx = end_idx + len(self.close_delim)
                
            tags.append(Tag(name=name, args=args, value=value))
            
        return tags

if __name__ == "__main__":
    # Test 1: Basic <mytag>value</mytag>
    util = TagUtility(open_delim='<', close_delim='>', inner_open_delim='</', inner_close_delim='>', tag_prefix='')
    t1 = util.generate("think", value="Hello", reason="test")
    print(f"Generated: {t1}")
    parsed = util.parse(t1)
    print(f"Parsed: {parsed}")
    assert parsed[0].name == "think"
    assert parsed[0].args["reason"] == "test"
    assert parsed[0].value == "Hello"

    # Test 2: \ntag:value\n structure
    # User said: "It should also work with a \ntag:value\n structure where the newlines are part of the tag structure"
    # This likely means: open_delim='\n', close_delim='\n'
    # and <mytag:arg=val>... so \n@mytag:arg=val\n...
    util_newline = TagUtility(
        open_delim='\\n', 
        close_delim='\\n', 
        inner_open_delim='\\n@', 
        inner_close_delim='\\n', 
        tag_prefix='\\n@'
    )
    # Using a literal string works better for verification
    t2 = util_newline.generate("tag", value="value123", arg="abc")
    print(f"Generated Newline Tag: {repr(t2)}")
    parsed2 = util_newline.parse(t2)
    print(f"Parsed: {parsed2}")
    assert parsed2[0].name == "tag"
    assert parsed2[0].value == "value123"
    assert parsed2[0].args["arg"] == "abc"

    # Test 3: Embedded tags
    blob = 'Some text <tag1:k="v1">val1</tag1> more text <tag2>val2</tag2> end'
    parsed_blob = util.parse(blob)
    print(f"Parsed Blob: {parsed_blob}")
    assert len(parsed_blob) == 2
    assert parsed_blob[0].name == "tag1"
    assert parsed_blob[1].name == "tag2"

    # Test 4: Malformed tags ignored
    blob_malformed = 'Some text <broken> no closing tag and maybe <another'
    parsed_malformed = util.parse(blob_malformed)
    print(f"Parsed Malformed: {parsed_malformed}")
    assert len(parsed_malformed) == 0

    # Test 5: Quotes
    t5 = util.generate("quote", value='a "quoted" word', q="test")
    print(f"Generated Quoted: {t5}")
    parsed5 = util.parse(t5)
    print(f"Parsed Quoted: {parsed5}")
    assert parsed5[0].value == 'a "quoted" word'
    assert parsed5[0].args["q"] == "test"

    print("All sanity checks passed.")
