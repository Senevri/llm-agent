import logging
import os
from typing import Dict, Any, List, Optional, Tuple
import yaml
from dataclasses import dataclass, field
from pathlib import Path

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("SkillsManager")

@dataclass
class SkillMetadata:
    name: str
    description: str
    version: str
    author: str
    category: str
    dependencies: List[str]
    metadata: dict = field(default_factory=dict)
    extensions: dict = field(default_factory=dict)
    frontmatter: dict = field(default_factory=dict)


class SkillsManager:
    """Manages discovery and loading of Agent Skills (SKILL.md)."""
    def __init__(self, skills_root: str | Path | list[str | Path]):
        if isinstance(skills_root, (str, Path)):
            skills_root = [skills_root]

        self.skills_root = [Path(p) for p in skills_root]
        self.catalog: Dict[str, SkillMetadata] = {}
        self.active_skills: List[str] = []

    def discover_skills(self):
        """Scan the skills root directory for directories containing SKILL.md."""
        logger.info(f"Discovering skills in {self.skills_root}...")
        for sr in self.skills_root:
            if not os.path.exists(sr):
                logger.error(f"Skills root {sr} does not exist.")
                continue

            for entry in os.scandir(sr):
                if entry.is_dir():
                    skill_md_path = os.path.join(entry.path, "SKILL.md")
                    if os.path.exists(skill_md_path):
                        try:
                            metadata = self._parse_skill_md(skill_md_path)
                            if metadata:
                                self.catalog[entry.name] = metadata
                                logger.info(f"Discovered skill: {entry.name}")
                        except Exception as e:
                            logger.error(f"Error parsing skill {entry.name}: {e}")




    def _parse_skill_md(self, path: str) -> Optional[SkillMetadata]:
        with open(path, encoding="utf-8") as f:
            content = f.read()

        lines = content.splitlines()

        if not lines or lines[0].strip() != "---":
            return None

        try:
            end = next(
                i for i, line in enumerate(lines[1:], start=1)
                if line.strip() == "---"
            )
        except StopIteration:
            return None

        metadata = yaml.safe_load("\n".join(lines[1:end])) or {}
        metadata = {str(k).lower(): v for k, v in metadata.items()}


        if not isinstance(metadata, dict):
            return None


        allowed = {
            "name", "description", "version",
            "author", "category", "dependencies",
            "metadata", "extensions", "frontmatter"
        }

        defaults = {
            "version"       : "0.1",
            "author"        : "lazy",
            "category"      : "uncategorized",
            "dependencies"  : [],
            "metadata"      : {},
            "extensions"    : {},
            "frontmatter"   : dict(metadata.copy()),
        }

        if md := metadata.get("metadata"):
            if isinstance(md, dict):
                metadata.update({k.lower():v for k, v in md.items()})
            else:
                metadata.update(md)


        extra_keys = set(metadata) - allowed
        if extra_keys:
            #logger.warning("Unknown skill frontmatter fields: %s", sorted(extra_keys))
                metadata["extensions"] ={
                    key: metadata[key] for key in extra_keys
                    }
        metadata = dict({
            key: (metadata.get(key) or defaults[key])
            for key in allowed
        })
        from pprint import pprint
        return SkillMetadata(**metadata)

    def get_skill_instructions(self, skill_id: str) -> Optional[str]:
        """Load the full instructions from the SKILL.md file."""
        skill_path = os.path.join(self.skills_root, skill_id, "SKILL.md")
        if not os.path.exists(skill_path):
            return None

        with open(skill_path, 'r', encoding='utf-8') as f:
            return f.read()

    def get_skill_resource(self, skill_id: str, resource_path: str) -> Optional[str]:
        """Load a resource relative to the skill directory."""
        full_path = os.path.normpath(os.path.join(self.skills_root, skill_id, resource_path))
        if not full_path.startswith(os.path.join(self.skills_root, skill_id)):
            logger.warning(f"Attempted out-of-bounds resource access: {full_path}")
            return None

        if not os.path.exists(full_path):
            return None

        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            logger.error(f"Error reading resource {full_path}: {e}")
            return None

    def get_catalog_summary(self) -> str:
        """Return a summary of available skills for the LLM."""
        if not self.catalog:
            return "No skills discovered."

        summary = ["Available Agent Skills:"]
        for skill_id, meta in self.catalog.items():
            summary.append(f"- {skill_id} ({meta.name}): {meta.description} (Category: {meta.category})")
        return "\n".join(summary)

if __name__=="__main__":
    from argparse import ArgumentParser
    parser = ArgumentParser()
    parser.add_argument("path", help="path to folder with .skills")
    args = parser.parse_args()

    sm = SkillsManager(Path(args.path) / ".skills")
    sm.discover_skills()
    print(sm.get_catalog_summary())