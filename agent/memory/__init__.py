import sys
from pathlib import Path
SOURCE_PATH = Path(__file__).resolve().parent.parent
if SOURCE_PATH not in map(Path, sys.path):
    sys.path.append(str(SOURCE_PATH))

from memory.simple_persist import SimpleMemory, Memory, generate_short_id
from memory.tags import Tag, TagUtility