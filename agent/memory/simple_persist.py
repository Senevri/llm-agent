import os
import sys
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any
import json

SCRIPT_DIR = Path(__file__).parent.parent.resolve()
MEMORY_DIR = SCRIPT_DIR.parent / "data" / "memory"

if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from llm_utils import Message
from custom_logger import setup_logging

logger = setup_logging("SimplePersist", level="DEBUG")



@dataclass
class Memory:
    id: str
    content: str
    active: bool = True
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "active": self.active,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Memory":
        return cls(
            id=str(data["id"]),
            content=str(data["content"]),
            active=bool(data.get("active", True)),
            tags=list(data.get("tags") or []),
        )


class SimpleMemory:
    def __init__(self, state, memory_file: Path = MEMORY_DIR / "memories.json", message_hook=None):
        self.state = state
        self.memory_file = Path(memory_file)
        self.get_messages = message_hook
        self._memories: list[Memory] = []

    def save(self):
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)
        payload = [m.to_dict() for m in self._memories]
        with self.memory_file.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

    def load(self):
        if not self.memory_file.exists():
            self._memories = []
            return
        with self.memory_file.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        self._memories = [Memory.from_dict(item) for item in raw if isinstance(item, dict)]

    def check_missing_memories(self, messages: list[dict | Message]) -> list[Memory]:
        msgs = [
            m.content if isinstance(m, Message) else m.get("content", "")
            for m in messages
        ]
        return [
            mem for mem in self._memories
            if mem.active and not any(mem.content in text for text in msgs)
        ]

    def create(self, memory: Memory) -> bool:
        if any(m.id == memory.id for m in self._memories):
            return False
        if any(m.content == memory.content and m.active for m in self._memories):
            return False
        self._memories.append(memory)
        return True

    def forget(self, memory_id: str) -> bool:
        for memory in self._memories:
            if memory.id == memory_id:
                memory.active = False
                return True
        return False

    def find(self, memory_id) -> Memory | None:
        for memory in self._memories:
            if memory.id == memory_id:
                return memory

    # unnecessary due to mutation?
    def update(self, memory:Memory) -> bool:
        old = self.find(memory.id)
        if old:
            logger.info(f"Updated memory: {old.to_dict()} to {memory.to_dict()}")
            old.content = memory.content
            return True

        return False # Could create memory here