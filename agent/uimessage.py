from queue import Queue
from dataclasses import dataclass, field
from typing import Any
from custom_logger import setup_logging

logger = setup_logging("UIMessages", level="ERROR")

def _make_stringifier():
    try:
        from rich.console import Console
        from io import StringIO

        def stringify(content):
            try:
                buffer = StringIO()
                Console(file=buffer, force_terminal=False).print(content)
                return buffer.getvalue().rstrip()
            except Exception:
                return str(content)

        return stringify

    except ImportError:
        return str


stringify = _make_stringifier()


@dataclass
class UIMessage:
    kind: str
    content: Any
    style: str | None = None
    end: str = "\n" # Hacky
    #kwargs: field(default_factory=dict, default=None)


class UIMessageQueue:
    def __init__(self):
        logger.info("Initialized")
        self.queue = Queue()

    def post(self, content, kind="print", style=None, **kwargs):
        logger.info(f"Message: {stringify(content)}")
        self.queue.put(UIMessage(kind, content, style, **kwargs))

    def drain(self):
        #logger.info("Drain")
        while not self.queue.empty():
            yield self.queue.get()
