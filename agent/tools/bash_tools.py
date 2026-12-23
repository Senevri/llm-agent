# bash_tools.py
import logging
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Union

project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from custom_logger import setup_logging
from llm_utils import decode_output
from tools import WORKSPACE_DIR

logger = setup_logging(level="WARNING", colors=True)

TOOL_TIMEOUT = int(os.getenv("AGENT_TOOL_TIMEOUT", "60"))
MAX_OUTPUT_LENGTH = int(os.getenv("AGENT_MAX_OUTPUT_LENGTH", "20000"))

EXECUTABLE = "/bin/bash"
if platform.system() == "Windows":
    # EXECUTABLE = "C:\\Windows\\System32\\bash.exe"
    # userprofile = os.getenv('USERPROFILE')
    # EXECUTABLE = f"{userprofile}\\scoop\\shims\\bash.exe"
    EXECUTABLE = None


def _resolve_cwd(cwd: Optional[Union[str, Path]]) -> Path:
    return Path.cwd() if cwd is None else Path(cwd)


def find_shell():
    if platform.system() == "Windows":
        candidates = [
            os.getenv("COMSPEC", r"C:\Windows\System32\cmd.exe"),
            shutil.which("powershell.exe"),
            shutil.which("pwsh.exe"),
        ]
    else:
        candidates = [
            "/bin/bash",
            shutil.which("bash"),
            "/bin/sh",
        ]

    userprofile = os.getenv("USERPROFILE")
    if userprofile:
        candidates.insert(
            0, str(Path(userprofile) / "scoop" / "shims" / "bash.exe")
        )

    return next(
        (
            candidate
            for candidate in candidates
            if candidate and Path(candidate).exists()
        ),
        None,
    )


def run_shell(
    command: str,
    executable: str | None = None,
    cwd: Optional[Union[str, Path]] = None,
    F_U_LLM=False,
) -> str:
    """Execute a shell command using the best available shell.

    Perform the action by beginning with this function. If you are having trouble, iterate
    through various options until you are satisfied. Before running long-running or blocking
    commands, notify the user what you are doing. If the output is truncated, summarize results
    and continue.

    Args:
        command: The command to execute.
        executable: Optional shell executable path. Auto-detected if not provided.
        cwd: Working directory for command execution. Defaults to current directory.

        Command output with exit code.
    """
    effective_cwd = _resolve_cwd(cwd)
    executable = executable or find_shell()

    if not executable:
        return "Error: No supported shell found."

    name = Path(executable).name.lower()

    if name in ("bash", "bash.exe"):
        return _run_bash(
            command, cwd=effective_cwd, executable=executable, F_U_LLM=F_U_LLM
        )

    return run_command(
        command, cwd=effective_cwd, executable=executable, F_U_LLM=F_U_LLM
    )


def run_cmd(
    command: str,
    executable=EXECUTABLE,
    cwd: Optional[Union[str, Path]] = None,
) -> str:
    return run_command(command, cwd=_resolve_cwd(cwd))


def find_bash():
    candidates = [EXECUTABLE]
    userprofile = os.getenv("USERPROFILE")
    if userprofile and Path(userprofile).exists():
        candidates.append(
            str(Path(userprofile) / "scoop" / "shims" / "bash.exe")
        )

    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return ""


def run_bash(
    command: str,
    executable=EXECUTABLE,
    cwd: Optional[Union[str, Path]] = None,
    timeout=TOOL_TIMEOUT,
) -> str:
    "runs a bash command; falls back to host shell if bash not available"
    effective_cwd = str(_resolve_cwd(cwd))
    if executable:
        return _run_bash(
            command, cwd=effective_cwd, executable=executable, timeout=timeout
        )
    return run_command(command, cwd=effective_cwd, timeout=timeout)


def _run_bash(
    command: str,
    cwd: Optional[Union[str, Path]] = None,
    executable=None,
    timeout=TOOL_TIMEOUT,
    F_U_LLM=False,
) -> str:
    """Execute a bash command inside the container environment."""
    logger.info(f"Executing bash: {command}")
    bash = find_bash() or executable

    if not bash:
        return "Error: bash executable not found."

    # THE FIX: Build a list of arguments.
    # subprocess will handle all OS-specific escaping and quoting for you.
    args: List[str] = [bash, "-c", command]

    return run_command(
        args, cwd=_resolve_cwd(cwd), timeout=timeout, F_U_LLM=F_U_LLM
    )


# Regex to detect shell metacharacters that require a shell to interpret
SHELL_META_REGEX = re.compile(r"(&&|\|\||\||>|<|;)")


def _format_subprocess_result(result: subprocess.CompletedProcess) -> str:
    """Helper to keep output formatting DRY (Don't Repeat Yourself)."""
    returncode_str = f"[exit={result.returncode}]"
    stdout = result.stdout or ("" if isinstance(result.stdout, str) else b"")
    stderr = result.stderr or ("" if isinstance(result.stderr, str) else b"")
    output_tuple = (
        stdout if isinstance(stdout, str) else decode_output(stdout),
        stderr if isinstance(stderr, str) else decode_output(stderr),
    )

    if result.returncode != 0 and not any(output_tuple):
        return f"{returncode_str} (no output)"

    output = "".join(output_tuple)

    if len(output) > MAX_OUTPUT_LENGTH:
        return (
            f"Output truncated to {MAX_OUTPUT_LENGTH} characters:\n\n"
            f"{output[:MAX_OUTPUT_LENGTH]} [...]\n{returncode_str}"
        )

    return f"{output}\n{returncode_str}"


def run_command(
    command: Union[str, List[str]],
    cwd: Optional[Union[str, Path]] = None,
    executable=None,
    timeout=TOOL_TIMEOUT,
    F_U_LLM=False,
) -> str:
    effective_cwd = str(_resolve_cwd(cwd))
    try:
        if isinstance(command, str):
            command = command.strip()

            # WINDOWS SAFEGUARD: If it's a shell script, force it through bash
            # because Windows doesn't natively understand shebangs (#!/bin/bash)
            if platform.system() == "Windows" and (
                command.endswith(".sh") or command.startswith("./")
            ):
                bash = find_bash()
                if bash:
                    logger.info(
                        "Windows detected: Routing .sh script through bash for compatibility."
                    )
                    command = [bash, "-c", command]
                else:
                    return "Error: bash not found, cannot execute shell script on Windows."

            # SHELL OPERATOR CHECK
            elif SHELL_META_REGEX.search(command) or F_U_LLM:
                bash = find_bash()
                if platform.system() == "Windows" and bash:
                    logger.info(
                        "Detected shell operators. Routing through bash -c."
                    )
                    command = [bash, "-c", command]
                else:
                    logger.info("Detected shell operators. Using shell=True.")
                    return _run_with_shell(command, effective_cwd, timeout=timeout)
            else:
                # Safe, simple command
                command = shlex.split(command)

        # 2. Execute (command is now guaranteed to be a List[str])
        result = subprocess.run(
            command,
            shell=False,  # CRITICAL: Keep this False for list execution
            capture_output=True,
            text=False,
            timeout=float(timeout),
            cwd=effective_cwd,
        )

        return (
            f"> {' '.join(command)}\n" + _format_subprocess_result(result)
        )

    except subprocess.TimeoutExpired:
        return "Error: Command timed out."
    except FileNotFoundError as e:
        return f"Execution error: Executable not found. Details: {str(e)}"
    except Exception as e:
        return f"Execution error: {str(e)}"


def _run_with_shell(
    command: str,
    cwd: Optional[Union[str, Path]] = None,
    executable=None,
    timeout=TOOL_TIMEOUT,
) -> str:
    """Fallback for when shell operators are used but bash isn't available."""
    effective_cwd = str(_resolve_cwd(cwd))
    try:
        result = subprocess.run(
            command,
            shell=True,  # Uses cmd.exe on Windows, /bin/sh on Linux
            capture_output=True,
            text=True,
            timeout=float(timeout),
            cwd=effective_cwd,
        )
        return _format_subprocess_result(result)
    except subprocess.TimeoutExpired:
        return "Error: Command timed out."
    except Exception as e:
        return f"Execution error: {str(e)}"
