import os
import sys
import string
import random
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
from git_backup import git_backup

logger = setup_logging("SimplePersist", level="DEBUG")


def generate_short_id(length: int = 8) -> str:
    """Generate a non-colliding short ID of specified length (default: 8 chars).

    Uses alphanumeric characters to create relatively short but unique IDs.
    The ID is generated randomly, and the caller should check for collisions
    using SimpleMemory.check_id_collision() if needed.

    Args:
        length: Length of the ID string (default 8, max recommended 12)

    Returns:
        A randomly generated short ID string
    """
    if length < 1 or length > 32:
        raise ValueError("ID length must be between 1 and 32")

    characters = string.ascii_lowercase + string.digits
    return ''.join(random.choice(characters) for _ in range(length))
@dataclass
class Memory:
    # NOTE: FINISHED CLASS. Inherit or compose, DO NOT EXTEND.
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

# @dataclass
# class TaggedMemory(Memory):

    def matches_tags(self, required_tags: list[str]) -> bool:
        """Check if this memory has all the required tags."""
        if not required_tags:
            return True
        return all(tag in self.tags for tag in required_tags)

    def add_tag(self, tag: str) -> bool:
        """Add a tag if not already present. Returns True if added."""
        if tag not in self.tags:
            self.tags.append(tag)
            return True
        return False

    def remove_tag(self, tag: str) -> bool:
        """Remove a tag if present. Returns True if removed."""
        if tag in self.tags:
            self.tags.remove(tag)
            return True
        return False


class SimpleMemory:
    # NOTE: PONDER ON THE MEANING OF SIMPLE.
    def __init__(self, state, memory_file: Path = MEMORY_DIR / "memories.json", message_hook=None):
        self.state = state
        self.memory_file = Path(memory_file)

        self.get_messages = message_hook
        self._memories: list[Memory] = []
        self.load()

    @git_backup
    def save(self):
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = self.memory_file.with_suffix(".tmp")

        payload = [m.to_dict() for m in self._memories]
        with temp_file.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())

        temp_file.replace(self.memory_file)
        return self.memory_file

    # @git_backup
    def load(self):
        if not self.memory_file.exists():
            self._memories = []
            return
        with self.memory_file.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        self._memories = [Memory.from_dict(item) for item in raw if isinstance(item, dict)]
        return self.memory_file

    def check_id_collision(self, memory_id: str) -> bool:
        """Check if a given memory ID already exists in storage.

        Args:
            memory_id: The ID to check for collisions

        Returns:
            True if the ID already exists (collision), False if it's unique
        """
        return any(m.id == memory_id for m in self._memories)

    def check_missing_memories(
            self, messages: list[dict | Message],
            required_tags: list[str] | None = None) -> list[Memory]:
        msgs = [
            m.content if isinstance(m, Message) else m.get("content", "")
            for m in messages
        ]
        return [
            mem for mem in self._memories
            if mem.active
            and not any(mem.content in text for text in msgs)
            and (required_tags is None or mem.matches_tags(required_tags))
        ]

    def find_by_content(self, content):
        return [
            mem for mem in self._memories
            if mem.active
            and mem.content == content
        ]

    def find_by_tags(self, required_tags: list[str]) -> list[Memory]:
        """Find all active memories that have all the required tags."""
        return [
            mem for mem in self._memories
            if mem.active and mem.matches_tags(required_tags)
        ]

    def add_tags_to_memory(self, memory_id: str, tags: list[str]) -> bool:
        """Add tags to a memory."""
        memory = self.find(memory_id)
        if memory:
            added = False
            for tag in tags:
                if memory.add_tag(tag):
                    added = True
            if added:
                self.save()
            return True
        return False

    def remove_tags_from_memory(self, memory_id: str, tags: list[str]) -> bool:
        """Remove tags from a memory."""
        memory = self.find(memory_id)
        if memory:
            removed = False
            for tag in tags:
                if memory.remove_tag(tag):
                    removed = True
            if removed:
                self.save()
            return True
        return False

    def create(self, memory: Memory) -> bool:
        if any(m.id == memory.id for m in self._memories):
            return False
        if any(m.content == memory.content and m.active for m in self._memories):
            return False
        self._memories.append(memory)
        logger.info(f"created memory {memory}")
        self.save()
        return True


    def forget(self, memory_id: str) -> bool:
        for memory in self._memories:
            if memory.id == memory_id:
                if not memory.active:
                    return True
                memory.active = False
                self.save()
                return True
        return False

    def find(self, memory_id) -> Memory | None:
        for memory in self._memories:
            if memory.id == memory_id:
                logger.info(f"found memory {memory}")
                return memory

    # unnecessary due to mutation?
    def update(self, memory:Memory) -> bool:
        old = self.find(memory.id)
        if old:
            logger.info(f"Updated memory: {old.to_dict()} to {memory.to_dict()}")
            old.content = memory.content
            self.save()
            return True

        return False # Could create memory here

#...NOTE: No? Do that in __init__.py

# LLM NONSENSE: # Export for use by other modules
# __all__ = ['Memory', 'SimpleMemory', 'generate_short_id']
