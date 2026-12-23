# Git decorator


import os
import logging
from pathlib import Path
from functools import wraps

from git import Repo

from custom_logger import setup_logging
logger = setup_logging(__name__, level="WARNING")

SOURCE_DIR = Path(__file__).parent.resolve()

# SOURCE_DIR is assumed to already exist in your project.
MEMORY_DIR = (Path(SOURCE_DIR) / ".." / "data" / "memory").resolve()
GIT_DIR = MEMORY_DIR / ".git"

BACKUP_EXTENSIONS = {".json", ".py", ".txt", ".md"}


def _get_repo():
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)

    if not GIT_DIR.exists():
        Repo.init(MEMORY_DIR)

    return Repo(MEMORY_DIR)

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

    repo = _get_repo()
    repo_root = repo.working_tree_dir
    if repo_root is None:
        logger.warning("Cannot back up: repository has no working tree")
        return

    repo_root = Path(repo_root).resolve()

    relative_paths = []
    for path in files:
        try:
            relative_paths.append(path.resolve().relative_to(repo_root).as_posix())
        except ValueError:
            # NO YOU IDIOT THERE IS NO OUTSIDE REPO
            #logger.warning("Skipping backup file outside repo: %s", path)
            relative_paths.append(path.resolve().as_posix())

    if not relative_paths:
        return

    repo.index.add(relative_paths)

    # Avoid creating empty commits.
    if repo.head.is_valid():
        changed = bool(repo.index.diff("HEAD"))
    else:
        changed = bool(repo.index.entries)

    if changed:
        repo.index.commit(f"Backup: {func.__name__}")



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
