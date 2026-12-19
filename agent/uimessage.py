from queue import Empty, Queue
from dataclasses import dataclass, field
from typing import Any
from custom_logger import setup_logging
import threading

logger = setup_logging("UIMessages", level="ERROR")
exc_logger = setup_logging("ExceptionLogger", level="ERROR")

def _make_stringifier():
    try:
        from rich.console import Console
        from io import StringIO

        def stringify(content):
            try:
                buffer = StringIO()
                Console(file=buffer, force_terminal=False).print(content)
                return buffer.getvalue().rstrip()
            except Exception as ex:
                exc_logger.info(ex, stack_info=True)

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
    _instances: dict[str, "UIMessageQueue"] = {}
    _lock = threading.Lock()

    def __new__(cls, name: str = "ui_messages"):
        with cls._lock:
            inst = cls._instances.get(name)
            if inst is None:
                inst = super().__new__(cls)
                inst._initialized = False
                cls._instances[name] = inst
            return inst

    def __init__(self, name: str = "ui_messages"):

        self._init_lock = threading.Lock()
        with self._init_lock:
            if getattr(self, "_initialized", False):
                return
            self.name = name
            self.queue = Queue()
            self._initialized = True
        logger.info("Initialized queue '%s'", name)

    def post(self, content, kind="print", style=None, **kwargs):
        logger.info(f"Message: {stringify(content)}")
        self.queue.put(UIMessage(kind, content, style, **kwargs))

    # def drain(self):
    #     #logger.info("Drain")
    #     while not self.queue.empty():
    #         yield self.queue.get()
    def drain(self): # new vibecode impl
        while True:
            try:
                yield self.queue.get_nowait()
            except Empty:
                break
