# Patterns

## 1. Probe, extract, assemble

Three tools, each tiny, each testable.

| Stage | Tool | Output |
|-------|------|--------|
| Observe | `dump_<source>` | raw structure as JSON (every node: role/type, name, id, depth, text) |
| Extract | `extract_<thing>` | only the fields you want, selected by stable attributes |
| Assemble | glue / `render_<thing>` | the deliverable, built from the extract output |

Example: turning a scraped UI tree into a transcript.

1. `dump_tree` prints every node as JSON lines. You read it once and find what really identifies a message
   (a role name, an automation id, a landmark) instead of what you assumed (positions, Y coordinates).
2. `extract_messages --by role` selects nodes using those attributes. Its selftest uses a 10-node fixture
   copied from the dump.
3. `render_markdown` turns the message list into text. It knows nothing about the UI.

When the UI changes, only stage 2's selectors change. Stages 1 and 3 and all selftests keep working,
and the selftest fixture tells you in seconds whether the new selectors are right.

## 2. Tools that make tools

Signal: your last three tools each started with the same 30 lines (argument parsing for a file format,
fixture helpers, an output schema).

Make `new_<family>_tool`:

```python
# tools/new_parser_tool/tool.py  (sketch)
def run(args):
    subprocess.check_call([sys.executable, SKILLS/"toolsmith.py", "new", args.name,
                           "--desc", args.desc, "--uses", "probe", "--tags", "parser"])
    # then overwrite tools/<name>/tool.py with the family template, filling in args.format
    return {"created": args.name}
```

Its selftest creates a throwaway tool in a temp workspace and runs that tool's `--selftest`.
Now every new parser starts with a working harness and the agent writes only the parsing rule.

## 3. Fixtures are part of the tool

Copy a small real sample from the probe output into the selftest, as an inline string.
A selftest on invented data proves nothing about real data; a selftest on a real excerpt turns every future break into a one-line failure.

## 4. Reading the ledger

`toolsmith ledger` groups commands by shape (verbs and flags kept, values blanked).
`3x  grep -c _ PATH` means you ran the same kind of command three times. That is the shape of a tool with
arguments `pattern` and `file`. Promote it, and the next run costs one call, not a retyped script.

## 5. Choosing granularity

- Smaller than "one function": not worth a tool.
- Bigger than "one verb": split it. `fetch_and_parse_and_report` is three tools.
- A good test: can you describe it in one line without "and"?
