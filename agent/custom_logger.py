import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, Union
from logging import Handler
import platform

LevelLike = Union[int, str]


def _to_level(level: LevelLike) -> int:
    if isinstance(level, int):
        return level
    value = logging.getLevelName(level.upper())   # "WARN" -> 30, "Warn" -> 30
    if not isinstance(value, int):
        raise ValueError(f"Unknown log level: {level!r}")
    return value


def _is_file(h: logging.Handler) -> bool:
    return isinstance(h, logging.FileHandler) and hasattr(h, "baseFilename")


def _is_console(h: logging.Handler) -> bool:
    # FileHandler subclasses StreamHandler, so isinstance(h, StreamHandler)
    # matches files too. Exclude them explicitly.
    return isinstance(h, logging.StreamHandler) and not _is_file(h)


class SimpleColorFormatter(logging.Formatter):
    format_str = '%(asctime)s | %(levelname)s | %(name)s | %(message)s'
    dark_grey = "\x1b[90;20m"
    grey = "\x1b[38;20m"
    green = "\x1b[32;20m"
    yellow = "\x1b[33;20m"
    red = "\x1b[31;20m"
    bold_red = "\x1b[31;1m"
    reset = "\x1b[0m"

    FORMATS = {
        logging.DEBUG: dark_grey + format_str + reset,
        logging.INFO: grey + format_str + reset,
        logging.WARNING: yellow + format_str + reset,
        logging.ERROR: red + format_str + reset,
        logging.CRITICAL: bold_red + format_str + reset
    }

    def format(self, record):
        log_fmt = self.FORMATS.get(record.levelno, self.format_str)
        return logging.Formatter(log_fmt).format(record)


if platform.system() == "Windows":
    import colorama
    colorama.init()
    from colorama import just_fix_windows_console
    #from termcolor import colored
    just_fix_windows_console()

class LoggerWrap:
    FORMAT = '%(asctime)s - %(levelname)s - %(name)s - %(message)s'
    DATEFMT = "%H:%M:%S"

    def _default_formatter(self) -> logging.Formatter:
        return logging.Formatter(self.FORMAT, datefmt=self.DATEFMT)

    def _handlers(self, predicate) -> list[logging.Handler]:
        return [h for h in self._logger.handlers if predicate(h)]

    def _attach_file_handler(self, log_dir: Path, filename: str, formatter, level: int) -> Path:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / filename
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(formatter)
        fh.setLevel(level)
        self._logger.addHandler(fh)
        return log_path

    def __init__(self, name: str = "UnifiedAgent", level: LevelLike = "INFO",
                 log_dir: Optional[Path] = None, file_level: LevelLike = "DEBUG", colors: bool = False):
        self._logger = logging.getLogger(name)
        self._logger.propagate = False
        console_level = _to_level(level)
        file_lvl = _to_level(file_level)
        self._logger.setLevel(min(console_level, file_lvl))

        sh = self.set_colors(colors)
        if sh:
            sh.setLevel(console_level)
            self._logger.addHandler(sh)

        if not self._handlers(_is_file):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            log_path = self._attach_file_handler(
                log_dir or (Path.cwd() / "logs"),
                f"{name}_{stamp}.log",
                self._default_formatter(),
                file_lvl,
            )
            self._logger.info("%s logging initialized at %s", name, log_path)

    def set_colors(self, colors: bool):
        fmt = SimpleColorFormatter(self.FORMAT, datefmt=self.DATEFMT) if colors else self._default_formatter()
        console_handlers = self._handlers(_is_console)
        if not console_handlers:
            sh = logging.StreamHandler()
            sh.setFormatter(fmt)
            return sh
        for h in console_handlers:
            h.setFormatter(fmt)

    def set_log_dir(self, new_log_dir: Path) -> None:
        old = self._handlers(_is_file)
        prev = old[0] if old else None
        for h in old:
            self._logger.removeHandler(h)
            h.close()

        filename = Path(prev.baseFilename).name if prev else f"{self._logger.name}_{datetime.now():%Y%m%d_%H%M%S}.log"
        formatter = prev.formatter if prev and prev.formatter else self._default_formatter()
        level = prev.level if prev else logging.DEBUG

        log_path = self._attach_file_handler(new_log_dir, filename, formatter, level)
        self._logger.info("Log directory changed. Now logging to %s", log_path)

    def __getattr__(self, name: str):
        return getattr(self._logger, name)

    def set_console_level(self, level: LevelLike) -> None:
        """What the REPL's loglevel command should call. Never touches the file."""
        lvl = _to_level(level)
        for h in self._logger.handlers:
            if _is_console(h):
                h.setLevel(lvl)
        file_lvls = [h.level for h in self._logger.handlers if _is_file(h)]
        self._logger.setLevel(min([lvl, *file_lvls]))

    @property
    def log_file(self) -> Optional[Path]:
        for h in self._logger.handlers:
            if _is_file(h):
                base = getattr(h, "baseFilename", None)
                if base:
                    return Path(base)
        return None


    @property
    def log_dir(self) -> Optional[Path]:
        return self.log_file.parent if self.log_file else None


class LoggerFactory:
    loggers = {}

    def __init__ (self):
        pass

    def get_logger(
            self, name: str = "UnifiedAgent",
            level: LevelLike = "INFO",
            log_dir: Optional[Path] =
            None,
            colors: bool = False) -> LoggerWrap:

        logger = self.loggers.get(name, None)
        if not logger:
            self.loggers[name] = LoggerWrap(name=name, level=level, log_dir=log_dir, colors=colors)
            logger = self.loggers[name]
        else:
            if level != "INFO":
                logger.set_console_level(level)
            if colors:
                logger.set_colors(colors)
            if log_dir:
                logger.set_log_dir(log_dir)

        return logger

factory = LoggerFactory()

def setup_logging(
        name: str = "UnifiedAgent",
        prefix: str = "",
        level: LevelLike = "INFO",
        log_dir: Optional[Path] = None,
        colors: bool = False
        ) -> LoggerWrap:
    return factory.get_logger(name=f"{prefix}{name}", level=level, log_dir=log_dir, colors=colors)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("httpcore2").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("markdown_it").setLevel(logging.WARNING)
logging.getLogger("ddgs").setLevel(logging.WARNING)


if __name__ == "__main__":
    log = setup_logging("test", level="WARNING", log_dir=Path.cwd() / "logs", colors=True)
    log.debug("test")
    log.info("test")
    log.warning("test")
    log.error("test")
    log.critical("test")
    log.set_console_level("DEBUG")
    log.debug("test")
    log.info("test")
    log.warning("test")
    log.error("test")
    log.critical("test")

    # Test: do messages go to files?