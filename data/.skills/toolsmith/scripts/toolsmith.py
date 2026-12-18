#!/usr/bin/env python3
"""toolsmith: find, scaffold, verify and promote tools. Stdlib only.

Subcommands:
  find KEYWORD...        search existing tools (do this BEFORE writing anything)
  list                   all tools + verified status
  new NAME --desc "..."  scaffold a tool (tool.py + tool.json) with a selftest stub
  check [NAME]           run selftests; only passing tools count as verified
  run NAME -- ARGS...    run a tool (warns if unverified), recorded in the ledger
  sh "CMD"               run a shell command AND record it; nudges on repeats
  ledger [suggest]       show repeated command shapes worth promoting to tools
  probe PATH|-           print the *shape* of a JSON file / directory / text file

Env: TOOLSMITH_ROOT (default: cwd), TOOLSMITH_NUDGE_AT (default 2).
"""
import argparse, difflib, json, os, re, shlex, subprocess, sys, time
from pathlib import Path

ROOT = Path(os.environ.get("TOOLSMITH_ROOT", ".")).resolve()
TOOLS = ROOT / "tools"
STATE = ROOT / ".toolsmith"
LEDGER = STATE / "ledger.jsonl"
STATUS = STATE / "status.json"
NUDGE_AT = int(os.environ.get("TOOLSMITH_NUDGE_AT", "2"))
SIMILAR = 0.8
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def eprint(*a):
    print(*a, file=sys.stderr)


# ---------------------------------------------------------------- ledger ----
def _norm_token(t, first_positional):
    if re.fullmatch(r"-{1,2}[\w-]+(=.*)?", t):
        return t.split("=")[0]
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return "N"
    if "/" in t or "\\" in t or re.search(r"\.\w{1,5}$", t):
        return "PATH"
    if first_positional and re.fullmatch(r"[a-z][a-z-]{1,12}", t):
        return t  # probably a subcommand (git log, docker ps)
    return "_"


def normalize(cmd):
    """Reduce a command to its *shape*: keep verbs and flags, blank out values."""
    lines = []
    for raw in cmd.strip().splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        try:
            toks = shlex.split(raw)
        except ValueError:
            toks = raw.split()
        if not toks:
            continue
        out, seen_pos = [os.path.basename(toks[0])], False
        for t in toks[1:]:
            is_flag = t.startswith("-")
            out.append(_norm_token(t, not seen_pos))
            if not is_flag:
                seen_pos = True
        lines.append(" ".join(out))
    return " ; ".join(lines)


def read_ledger(limit=1000):
    if not LEDGER.exists():
        return []
    out = []
    for line in LEDGER.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def record(cmd, rc, tool=None):
    STATE.mkdir(parents=True, exist_ok=True)
    entry = {"t": int(time.time()), "cmd": cmd, "sig": normalize(cmd), "rc": rc}
    if tool:
        entry["tool"] = tool
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def similar(a, b):
    return bool(a) and bool(b) and difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR


def clusters(entries):
    """Group ledger entries (that were NOT tool runs) by command shape."""
    groups = []
    for e in entries:
        if e.get("tool") or not e.get("sig"):
            continue
        for g in groups:
            if similar(g["sig"], e["sig"]):
                g["items"].append(e)
                break
        else:
            groups.append({"sig": e["sig"], "items": [e]})
    return sorted(groups, key=lambda g: -len(g["items"]))


# ----------------------------------------------------------------- tools ----
def tool_dirs():
    if not TOOLS.exists():
        return []
    return sorted(p for p in TOOLS.iterdir() if (p / "tool.json").exists())


def manifest(d):
    try:
        return json.loads((d / "tool.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"name": d.name, "description": "(unreadable tool.json)", "tags": []}


def status():
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_tools(words):
    words = [w.lower() for x in words for w in re.split(r"\W+", x) if len(w) > 2]
    hits = []
    for d in tool_dirs():
        m = manifest(d)
        hay = " ".join([m.get("name", ""), m.get("description", ""), " ".join(m.get("tags", []))]).lower()
        score = sum(hay.count(w) for w in words)
        if score:
            hits.append((score, m))
    hits.sort(key=lambda x: -x[0])
    return hits


def cmd_find(a):
    hits = find_tools(a.keywords)
    if not hits:
        print("no matching tool. If you will do this more than once, build one: toolsmith new <name> --desc '...'")
        return 1
    st = status()
    for score, m in hits[:10]:
        flag = "verified" if st.get(m["name"], {}).get("ok") else "UNVERIFIED"
        print(f"{m['name']:<24} [{flag}] {m.get('description', '')}")
        if m.get("usage"):
            print(f"{'':<24} usage: {m['usage']}")
    return 0


def cmd_list(a):
    st = status()
    ds = tool_dirs()
    if not ds:
        print("(no tools yet)")
    for d in ds:
        m = manifest(d)
        flag = "ok " if st.get(d.name, {}).get("ok") else "???"
        uses = f"  uses: {','.join(m['uses'])}" if m.get("uses") else ""
        print(f"[{flag}] {d.name:<22} {m.get('description', '')}{uses}")
    return 0


TOOL_PY = '''#!/usr/bin/env python3
"""__NAME__: __DESC__

Contract: arguments in, ONE JSON document on stdout, prose/logs on stderr,
exit 0 = success. Other tools may consume this output, so keep it stable.
"""
import argparse, json, sys

# Call other tools like libraries when this tool is built on them:
#   import subprocess; json.loads(subprocess.check_output(
#       [sys.executable, "tools/other/tool.py", "--arg", "x"]))


def run(args):
    """Do the work. Return a JSON-serialisable dict."""__SEED__
    raise NotImplementedError("implement run()")


def selftest():
    """Exercise run() on a tiny inline fixture. Raise (or assert) on failure.
    `toolsmith check` refuses to mark the tool verified until this passes,
    and a stub that just returns is not a test: assert on real output."""
    raise NotImplementedError("write a real selftest")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--selftest", action="store_true", help="run built-in test and exit")
    # p.add_argument("input")
    args = p.parse_args(argv)
    if args.selftest:
        selftest()
        print(json.dumps({"selftest": "ok"}))
        return 0
    json.dump(run(args), sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def cmd_new(a):
    if not NAME_RE.match(a.name):
        eprint("name must match [a-z][a-z0-9_]{1,40}")
        return 2
    d = TOOLS / a.name
    if d.exists():
        eprint(f"{a.name} already exists; improve it instead of making a copy")
        return 2
    hits = [m["name"] for s, m in find_tools(a.desc.split() + a.name.split("_")) if s >= 2]
    if hits and not a.force:
        eprint(f"similar tools exist: {', '.join(hits[:5])}. Extend one, or pass --force.")
        return 2
    seed = a.seed
    if a.from_last:
        gs = clusters(read_ledger())
        if gs:  # the most-repeated shape wins; its latest example is the seed
            seed = gs[0]["items"][-1]["cmd"]
    seed_txt = ""
    if seed:
        body = "\n".join("    # " + ln for ln in seed.splitlines())
        seed_txt = f'\n    # Promoted from this ad-hoc command; generalise its constants into arguments:\n{body}'
    d.mkdir(parents=True)
    (d / "tool.py").write_text(
        TOOL_PY.replace("__NAME__", a.name).replace("__DESC__", a.desc).replace("__SEED__", seed_txt),
        encoding="utf-8")
    (d / "tool.py").chmod(0o755)
    man = {
        "name": a.name,
        "description": a.desc,
        "usage": f"python tools/{a.name}/tool.py [args]   # JSON on stdout",
        "tags": a.tags.split(",") if a.tags else [],
        "uses": a.uses.split(",") if a.uses else [],
        "created": time.strftime("%Y-%m-%d"),
    }
    (d / "tool.json").write_text(json.dumps(man, indent=2) + "\n", encoding="utf-8")
    print(f"created tools/{a.name}/tool.py  (edit run() and selftest(), then: toolsmith check {a.name})")
    return 0


def cmd_check(a):
    names = [a.name] if a.name else [d.name for d in tool_dirs()]
    st = status()
    bad = 0
    for n in names:
        d = TOOLS / n
        if not (d / "tool.json").exists():
            eprint(f"{n}: no such tool")
            bad += 1
            continue
        m = manifest(d)
        problems = []
        if not m.get("description") or m["description"].startswith("(unreadable"):
            problems.append("manifest missing description")
        try:
            r = subprocess.run([sys.executable, str(d / "tool.py"), "--selftest"],
                               capture_output=True, text=True, timeout=60, cwd=ROOT)
            if r.returncode != 0:
                tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["failed"]
                problems.append("selftest: " + tail[0])
        except subprocess.TimeoutExpired:
            problems.append("selftest timed out (60s)")
        ok = not problems
        st[n] = {"ok": ok, "t": int(time.time()), "problems": problems}
        print(f"{'PASS' if ok else 'FAIL'}  {n}" + ("" if ok else "  -> " + "; ".join(problems)))
        bad += (not ok)
    STATE.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps(st, indent=2), encoding="utf-8")
    return 1 if bad else 0


def cmd_run(a):
    d = TOOLS / a.name
    if not (d / "tool.py").exists():
        eprint(f"no tool named {a.name}")
        return 2
    if not status().get(a.name, {}).get("ok"):
        eprint(f"[toolsmith] warning: {a.name} is not verified (run: toolsmith check {a.name})")
    argv = [x for x in a.args if x != "--"]
    rc = subprocess.call([sys.executable, str(d / "tool.py")] + argv, cwd=ROOT)
    record(f"{a.name} {' '.join(argv)}", rc, tool=a.name)
    return rc


def cmd_sh(a):
    cmd = sys.stdin.read() if a.cmd == "-" else a.cmd
    sig = normalize(cmd)
    prior = sum(1 for e in read_ledger() if not e.get("tool") and similar(sig, e.get("sig", "")))
    rc = subprocess.call(cmd, shell=True, cwd=ROOT, executable="/bin/bash" if os.name != "nt" else None)
    record(cmd, rc)
    n = prior + 1
    if n >= NUDGE_AT:
        eprint(f"[toolsmith] this command shape has now run {n}x. Stop re-emitting it.")
        hits = find_tools(re.findall(r"[A-Za-z]{4,}", cmd))
        if hits:
            eprint("[toolsmith] existing tool(s) that may already do this: " + ", ".join(m["name"] for _, m in hits[:3]))
        else:
            eprint("[toolsmith] promote it:  toolsmith new <name> --desc '<what it does>' --from-last")
    return rc


def cmd_ledger(a):
    gs = [g for g in clusters(read_ledger()) if len(g["items"]) >= NUDGE_AT]
    if not gs:
        print("no repeated command shapes yet")
        return 0
    for g in gs:
        print(f"{len(g['items'])}x  {g['sig'][:110]}")
        print(f"     e.g. {g['items'][-1]['cmd'].strip().splitlines()[0][:110]}")
    print("\npromote with: toolsmith new <name> --desc '...' --seed '<one of the commands>'")
    return 0


# ----------------------------------------------------------------- probe ----
def shape(o, depth=0, maxd=5):
    if isinstance(o, dict):
        if depth >= maxd:
            return "{...}"
        keys = list(o.items())
        out = {k: shape(v, depth + 1, maxd) for k, v in keys[:40]}
        if len(keys) > 40:
            out["..."] = f"+{len(keys) - 40} more keys"
        return out
    if isinstance(o, list):
        if not o:
            return []
        return [shape(o[0], depth + 1, maxd), f"... x{len(o)}"]
    return type(o).__name__


def cmd_probe(a):
    if a.path == "-":
        text = sys.stdin.read()
    else:
        p = Path(a.path)
        if p.is_dir():
            for q in sorted(p.rglob("*"))[:200]:
                if q.is_file():
                    print(f"{q.relative_to(p)}  ({q.stat().st_size} bytes)")
            return 0
        text = p.read_text(encoding="utf-8", errors="replace")
    try:
        print(json.dumps(shape(json.loads(text)), indent=2))
        return 0
    except ValueError:
        pass
    lines = text.splitlines()
    print(f"{len(lines)} lines, {len(text)} chars. First 15:")
    for ln in lines[:15]:
        print("  " + ln[:160])
    for delim, nm in ((",", "comma"), ("\t", "tab"), (";", "semicolon"), ("|", "pipe")):
        if lines and all(ln.count(delim) == lines[0].count(delim) > 0 for ln in lines[:20]):
            print(f"looks delimited ({nm}), {lines[0].count(delim) + 1} columns")
            break
    return 0


def main():
    p = argparse.ArgumentParser(prog="toolsmith", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="c", required=True)
    s = sp.add_parser("find"); s.add_argument("keywords", nargs="+"); s.set_defaults(f=cmd_find)
    s = sp.add_parser("list"); s.set_defaults(f=cmd_list)
    s = sp.add_parser("new"); s.add_argument("name"); s.add_argument("--desc", required=True)
    s.add_argument("--tags", default=""); s.add_argument("--uses", default="")
    s.add_argument("--seed", default=""); s.add_argument("--from-last", action="store_true")
    s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_new)
    s = sp.add_parser("check"); s.add_argument("name", nargs="?"); s.set_defaults(f=cmd_check)
    s = sp.add_parser("run"); s.add_argument("name"); s.add_argument("args", nargs=argparse.REMAINDER); s.set_defaults(f=cmd_run)
    s = sp.add_parser("sh"); s.add_argument("cmd"); s.set_defaults(f=cmd_sh)
    s = sp.add_parser("ledger"); s.add_argument("what", nargs="?", default="suggest"); s.set_defaults(f=cmd_ledger)
    s = sp.add_parser("probe"); s.add_argument("path"); s.set_defaults(f=cmd_probe)
    a = p.parse_args()
    sys.exit(a.f(a))


if __name__ == "__main__":
    main()
