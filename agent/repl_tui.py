#!/usr/bin/env python3

import asyncio
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout


# --------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------

@dataclass
class Message:
    source: str


@dataclass
class UserInput(Message):
    text: str


@dataclass
class Print(Message):
    text: str


@dataclass
class Shutdown(Message):
    pass


# --------------------------------------------------------------------
# Bus
# --------------------------------------------------------------------

class Bus:
    def __init__(self):
        self.mailboxes: dict[str, asyncio.Queue] = {}

    def register(self, name: str) -> asyncio.Queue:
        q = asyncio.Queue()
        self.mailboxes[name] = q
        return q

    async def send(self, target: str, msg: Message):
        queue = self.mailboxes.get(target)

        if queue is None:
            raise RuntimeError(f"Unknown mailbox: {target}")

        await queue.put(msg)

    async def broadcast(self, targets: list[str], msg: Message):
        for target in targets:
            await self.send(target, msg)


# --------------------------------------------------------------------
# Base module
# --------------------------------------------------------------------

class Module:

    def __init__(self, bus: Bus, name: str):
        self.bus = bus
        self.name = name
        self.mailbox = bus.register(name)

    async def send_ui(self, text: str):
        await self.bus.send(
            "ui",
            Print(
                source=self.name,
                text=text,
            )
        )

    async def run(self):
        raise NotImplementedError


# --------------------------------------------------------------------
# UI
# --------------------------------------------------------------------

class UI(Module):

    def __init__(self, bus: Bus):
        super().__init__(bus, "ui")
        self.console = Console()

    async def run(self):

        while True:

            msg = await self.mailbox.get()

            if isinstance(msg, Shutdown):
                return

            if isinstance(msg, Print):
                self.console.print(msg.text)


# --------------------------------------------------------------------
# Slash Commands
# --------------------------------------------------------------------

class CommandModule(Module):

    def __init__(self, bus):
        super().__init__(bus, "commands")

    async def run(self):

        while True:

            msg = await self.mailbox.get()

            if isinstance(msg, Shutdown):
                return

            if not isinstance(msg, UserInput):
                continue

            if not msg.text.startswith("/"):
                continue

            command = msg.text[1:]

            if command == "ping":
                await self.send_ui("[green]pong[/green]")

            elif command == "help":
                await self.send_ui(
                    "/ping\n"
                    "/help\n"
                    "/quit"
                )


# --------------------------------------------------------------------
# Dummy LLM
# --------------------------------------------------------------------

class LLMModule(Module):

    def __init__(self, bus):
        super().__init__(bus, "llm")

    async def run(self):

        while True:

            msg = await self.mailbox.get()

            if isinstance(msg, Shutdown):
                return

            if not isinstance(msg, UserInput):
                continue

            if msg.text.startswith("/"):
                continue

            await asyncio.sleep(1)

            await self.send_ui(
                f"[cyan]assistant:[/cyan] {msg.text}"
            )


# --------------------------------------------------------------------
# REPL
# --------------------------------------------------------------------

class REPL:

    def __init__(self, bus: Bus):
        self.bus = bus
        self.session = PromptSession()

    async def run(self):

        while True:

            text = await self.session.prompt_async("> ")

            if text.strip() == "/quit":

                shutdown = Shutdown(source="repl")

                await self.bus.broadcast(
                    ["ui", "llm", "commands"],
                    shutdown,
                )

                break

            message = UserInput(
                source="user",
                text=text,
            )

            await self.bus.broadcast(
                ["llm", "commands"],
                message,
            )


# --------------------------------------------------------------------
# Main
# --------------------------------------------------------------------

async def main():

    bus = Bus()

    ui = UI(bus)
    llm = LLMModule(bus)
    commands = CommandModule(bus)

    tasks = [
        asyncio.create_task(ui.run()),
        asyncio.create_task(llm.run()),
        asyncio.create_task(commands.run()),
    ]

    repl = REPL(bus)

    with patch_stdout(True):
        await repl.run()

    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())