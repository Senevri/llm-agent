# Git decorator
from functools import wraps
import logging
import os
from pathlib import Path
import sys
import threading

from git import Repo

SOURCE_DIR = Path(__file__).parent.resolve()
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

from custom_logger import setup_logging  # noqa: E402

logger = setup_logging(__name__, level="WARNING")

# The first allowed path defines the backup project root.
# CWD is the fallback (and is always an allowed path).
PROJECT_DIR = (
    Path(
        os.environ.get("ALLOWED_PATHS", "").split(",", 1)[0].strip()
        or os.getcwd()
    )
    .expanduser()
    .resolve()
)
GIT_DIR = PROJECT_DIR / "backup.git"
BACKUP_EXTENSIONS = {".json", ".py", ".txt", ".md"}
_GIT_LOCK = threading.Lock()


def _get_repo():
    created = not (GIT_DIR / "HEAD").exists()
    if created:
        Repo.init(str(GIT_DIR), bare=True)
    repo = Repo(str(GIT_DIR))
    if created:
        with repo.config_writer() as cfg:
            if not cfg.has_option("user", "name"):
                cfg.set_value("user", "name", "Backup Bot")
            if not cfg.has_option("user", "email"):
                cfg.set_value("user", "email", "backup@local")
    # Use the project directory as the working tree,
    # without touching its existing .git directory.
    repo.git.update_environment(GIT_WORK_TREE=str(PROJECT_DIR))
    return repo


def _find_files(value):
    if isinstance(value, (str, os.PathLike)):
        try:
            path = Path(value).expanduser().resolve(strict=True)
            if path.is_file() and path.suffix.lower() in BACKUP_EXTENSIONS:
                yield path
        except (OSError, ValueError):
            pass
    elif isinstance(value, dict):
        for item in value.values():
            yield from _find_files(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _find_files(item)


def _backup_files(func, args, kwargs):
    files = set()
    for value in (*args, *kwargs.values()):
        files.update(_find_files(value))
    if not files:
        return

    with _GIT_LOCK:
        repo = _get_repo()
        relative_paths = []
        for path in files:
            try:
                relative_paths.append(path.relative_to(PROJECT_DIR).as_posix())
            except ValueError:
                logger.warning("Skipping file outside backup project: %s", path)
        if not relative_paths:
            return

        repo.git.add("--", *relative_paths)
        # Avoid creating empty commits.
        if repo.head.is_valid():
            changed = bool(repo.git.diff("--cached", "--name-only").strip())
        else:
            changed = bool(repo.index.entries)
        if changed:
            repo.git.commit("-m", f"Backup: {func.__name__}")


def git_backup(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        result = func(*args, **kwargs)
        try:
            _backup_files(func, (*args, result), kwargs)
        except Exception:
            logger.exception("Git backup failed after %s", func.__name__)
        return result

    return wrapper
