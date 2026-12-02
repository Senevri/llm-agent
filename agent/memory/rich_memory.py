from pathlib import Path
import os
import json
import time
import uuid
import threading
from dataclasses import dataclass as _dc
from llm_utils import estimate_tokens, _role
from custom_logger import setup_logging
logger = setup_logging("ConversationMemory", level="INFO")


@_dc
class MemoryEntry:
    fact_id: str
    timestamp: str
    text: str
    importance: float
    tags: list
    source: str
    retention: str = "permanent"


class ConversationMemory:
    def __init__(self, workdir: Path):
        self.workdir = Path(workdir).resolve()
        self.memory_dir = self.workdir / "chat_memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.memory_dir / "conversation_log.jsonl"
        self.gist_path = self.memory_dir / "conversation_gist.md"
        self.important_json_path = self.memory_dir / "important_memory.json"
        self.important_md_path = self.memory_dir / "important_memory.md"
        self.context_state_path = self.memory_dir / "context_state.json"
        self._lock = threading.RLock()
        self.gist = self._load_gist()
        self.important = self._load_important()
        self.turn_counter = self._count_log_turns()
        self.clear_transient_memories()

    def _load_gist(self):
        try:
            if self.gist_path.exists():
                return self.gist_path.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        return ""

    def _load_important(self):
        out = []
        try:
            if self.important_json_path.exists():
                raw = json.loads(self.important_json_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        if isinstance(item, dict):
                            out.append(MemoryEntry(
                                fact_id=item.get("id", ""),
                                timestamp=item.get("timestamp", ""),
                                text=item.get("text", ""),
                                importance=float(item.get("importance", 0.5)),
                                tags=list(item.get("tags", []) or []),
                                source=item.get("source", ""),
                                retention=item.get("retention", "permanent")
                            ))
        except Exception:
            pass
        return out

    def _save_gist(self):
        self.gist_path.write_text((self.gist.strip() or "") + "\n", encoding="utf-8")

    def _save_important(self):
        payload = [
            {"id": e.fact_id, "timestamp": e.timestamp, "text": e.text,
             "importance": e.importance, "tags": e.tags, "source": e.source, "retention": e.retention}
            for e in self.important
        ]
        self.important_json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        lines = ["# Important Remembered Facts", ""]
        for e in sorted(self.important, key=lambda x: -x.importance):
            ts = f" ({', '.join(e.tags)})" if e.tags else ""
            lines.append(
                f"- [{e.retention} | {e.importance:.2f}] {e.text}{ts}"
            )
        self.important_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


    def clear_transient_memories(self):
        with self._lock:
            self.important = [e for e in self.important if e.retention == "permanent"]
            self._save_important()
    def _count_log_turns(self):
        if not self.log_path.exists():
            return 0
        n = 0
        try:
            with open(self.log_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if r.get("kind") == "turn":
                        n += 1
        except Exception:
            pass
        return n

    def append_log(self, kind, payload):
        rec = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, "payload": payload}
        with self._lock:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                fh.flush()

    def add_important(self, text, importance=0.7, tags=None, source="model", retention="permanent"):
        if not text or not str(text).strip():
            raise ValueError("Cannot remember an empty fact.")
        importance = max(0.0, min(1.0, float(importance)))
        from datetime import datetime, timezone
        entry = MemoryEntry(
            fact_id=uuid.uuid4().hex[:10],
            timestamp=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            text=str(text).strip(),
            importance=importance,
            tags=list(tags or []),
            source=source,
            retention=retention
        )
        with self._lock:
            self.important.append(entry)
            self._save_important()
        self.append_log("remembered", {"entry": {"fact_id": entry.fact_id, "text": entry.text,
                        "importance": entry.importance, "tags": entry.tags, "source": entry.source}})
        return entry

    def important_context_text(self):
        if not self.important:
            return "No explicitly remembered facts yet."
        lines = []
        for e in sorted(self.important, key=lambda x: -x.importance):
            tags = f" tags={e.tags}" if e.tags else ""
            lines.append(f"- [{e.importance:.2f}] {e.text}{tags}")
        return "\n".join(lines)

    def gist_context_text(self):
        return self.gist.strip() if self.gist.strip() else "(none yet)"

    def save_context_state(self, state):
        try:
            self.context_state_path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
        except Exception as exc:
            raise RuntimeError(f"Failed to write context state: {exc}") from exc

    def begin_turn(self):
        with self._lock:
            self.turn_counter += 1
            return self.turn_counter

    def maybe_compress_context(self, chat, messages, context_pct, reason):
        max_messages = int(os.getenv("CHAT_CONTEXT_LIMIT", "40"))
        threshold = float(os.getenv("CHAT_CONTEXT_THRESHOLD", "70"))
        keep_recent = int(os.getenv("CHAT_KEEP_RECENT", "8"))
        if context_pct < threshold and len(messages) <= max_messages:
            return False, messages
        system_message = messages[0] if messages and _role(messages[0]) == "system" else None
        start = 1 if system_message is not None else 0
        if len(messages) - start <= keep_recent:
            trimmed = ([messages[0]] if system_message is not None else []) + messages[-keep_recent:]
            while trimmed and _role(trimmed[-1]) == "tool":
                trimmed.pop()
            self.append_log("context_trimmed_hard", {"reason": reason, "kept": len(trimmed)})
            return False, trimmed
        compressible = messages[start:len(messages) - keep_recent]
        recent = messages[len(messages) - keep_recent:]
        try:
            summary = chat._summarize_messages(compressible, self.gist, self.turn_counter)
        except Exception as exc:
            #console.print(f"[bold yellow]Context compression failed: {exc}; trimming instead.[/bold yellow]")
            self.append_log("compression_failed", {"reason": str(exc)})
            idx = 0
            while idx < len(recent) and _role(recent[idx]) == "tool":
                idx += 1
            trimmed = ([messages[0]] if system_message is not None else []) + recent[idx:]
            return False, trimmed
        from datetime import datetime, timezone
        ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        new_parts = [f"## Compression @ {ts} (reason={reason})"]
        if self.gist.strip():
            new_parts.append("Previous gist:\n" + self.gist.strip())
        new_parts.append("Newly compressed turns:\n" + summary.strip())
        with self._lock:
            self.gist = "\n\n".join(new_parts)
            try:
                self._save_gist()
            except Exception as exc:
                logger.warning(f"[bold yellow]Could not persist gist: {exc}[/bold yellow]")
        new_messages = []
        if system_message is not None:
            new_messages.append(system_message)
        idx = 0
        while idx < len(recent) and _role(recent[idx]) == "tool":
            idx += 1
        new_messages.extend(recent[idx:])
        self.append_log("context_compressed", {
            "reason": reason, "context_pct": context_pct,
            "compressed": len(compressible), "kept": len(recent) - idx,
            "gist_chars": len(self.gist),
        })
        return True, new_messages

PLANNING_SYSTEM_PROMPT = """You are the PLANNING phase of a multi-phase assistant.
Return ONLY a JSON object with keys: goal, steps, tools_needed, memory_candidates, answer_shape.
No prose outside JSON."""
EXTRACTION_SYSTEM_PROMPT = """You are the MEMORY phase of a multi-phase assistant.
Return ONLY a JSON object with keys:
important, gist_addition, created_files.
important is a list of objects {"text","importance","tags", "retention"}.
retention must be either 'permanent' or 'transient'
Use 'permanent' for enduring user preferences, identity,
ongoing projects, and facts likely to matter across future sessions. "
Use 'transient' for temporary plans, current tasks, and
short-lived situational details.
Filter question: Would retaining this information improve a future conversation
after the current conversation has ended?"""