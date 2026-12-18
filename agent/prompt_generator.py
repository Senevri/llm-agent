import os
import json
import yaml
import sys
from pathlib import Path
from typing import Dict, List, Optional, Union, Any

from custom_logger import setup_logging

logger = setup_logging(colors=True)


SCRIPT_DIR = Path(__file__).resolve().parent

def _discover_candidate_dir(start: Path, test: Path):
    candidate_dir = start
    for i in range(0,4):
        if (candidate_dir / test).is_dir():
            return candidate_dir
        candidate_dir = candidate_dir.parent


def find_prompt_dir(paths:Optional[List[Path]] = None) -> Path:
    PROMPT_DIR = Path(os.getenv("AGENT_PROMPT_DIR", ".")) / "prompts"
    if not PROMPT_DIR.exists():

        potential_paths = [
            Path.cwd() / "prompts",
            Path.cwd() / "workspace" / "prompts",
            Path(SCRIPT_DIR) /"prompts",
            Path(SCRIPT_DIR).parent / "data" / "prompts",
            Path("/workspace/prompts")
            ]

        potential_paths.extend(paths or [])
        for path in potential_paths:
            if path.is_dir():
                if path / "profiles.yaml" in path.iterdir():
                    PROMPT_DIR = path
                    break

        if not PROMPT_DIR.is_dir():
            path = _discover_candidate_dir(Path.cwd(), Path("prompts"))
            if path:
                if path / "prompts" / "profiles.yaml" in (path / "prompts").iterdir():
                    PROMPT_DIR = (path / "prompts").resolve()


    if not PROMPT_DIR.is_dir():
        raise FileNotFoundError(
            "Failed to find prompts directory. "
            "Please set the AGENT_PROMPT_DIR environment variable or "
            "create a 'prompts' directory in the current working directory.")
    logger.info(f"Using prompts directory: {PROMPT_DIR}")
    return PROMPT_DIR.resolve()



class PromptGenerator:
    def __init__(self, prompts_dir: str = "prompts"):
        self.prompts_dir = find_prompt_dir([Path(prompts_dir)])
        self.profiles_path = self.prompts_dir / "profiles.yaml"
        self.snippets_dir = self.prompts_dir / "snippets"
        self._profiles = self._load_profiles()
        self.enabled_skills = ["all"]
        self.platform = "linux"
        self._prompt_cache = {}
        logger.info(f"Prompts directory: {self.prompts_dir}\n Available roles: {list(self._profiles.keys())}")

    def _load_profiles(self) -> Dict:
        if not self.profiles_path.exists():
            raise FileNotFoundError(f"Profiles file not found: {self.profiles_path}")
        with open(self.profiles_path, "r", encoding="utf-8") as f:
            self.data = yaml.safe_load(f)
            logger.debug("Profiles data: %s", self.data)
            return self.data.get("roles", {})


    def _get_platform_patches(self, platform_name: str):
        return self.data.get("platforms", {}).get(platform_name, {}).get("patches", {})



    def reload_profiles(self):
        self._profiles = self._load_profiles()

    def _get_enabled_skills(self, role_name: str) -> List[str]:
        if role_name not in self._profiles:
            raise ValueError(f"Unknown role: {role_name}")

        profile = self._profiles[role_name]
        return profile.get("skills", [])

    def get_role_names(self) -> List[str]:
        return list(self._profiles.keys())

    def _get_prompt_parts(self, profile):
        assert isinstance(profile, dict)

        snippets = list(profile.get("snippets", []))
        patches = self._get_platform_patches(self.platform)
        logger.debug("platform patches: %s, snippets: %s", patches, snippets)
        if patches:
            logger.debug("platform patches found:", patches)
        for i, snippet_name in enumerate(snippets):
            if snippet_name in patches:
                #index matters
                snippets.remove(snippet_name)
                snippets.insert(i, patches[snippet_name])
                logger.info (f"patched {snippet_name} with {patches[snippet_name]}")
        logger.debug("snippets: %s", snippets)
        prompt_parts = []
        for snippet_name in snippets:
            snippet_path = self.snippets_dir / f"{snippet_name}.md"
            if not snippet_path.exists():
                raise FileNotFoundError(f"Snippet file not found: {snippet_path}")
            content = snippet_path.read_text(encoding="utf-8").strip()
            prompt_parts.append(content)

        return prompt_parts

    def generate_prompt(self,
                        role_name: str,
                        profile: Optional[Dict[str, Any]] = None,
                        **kwargs
                        ) -> str:
        logger.debug(f"--------{role_name}------")
        if profile:
            json.dumps(profile) # validate lite
            if role_name in profile.keys():
                self._profiles.update(profile)
        elif role_name not in self._profiles:
            raise ValueError(f"Unknown role: {role_name}")
        profile = profile or self._profiles[role_name]
        if not isinstance(profile, dict):
            logger.exception(f"PROMPTGEN FAIL {profile}")
        prompt_parts = self._get_prompt_parts(profile)

        prompt = "\n\n".join(prompt_parts).strip()
        for k, v in kwargs.items():
            prompt = prompt.replace(f"<{k}>", str(v))
        # self.enabled_skills = self._get_enabled_skills(role_name)

        return f"{prompt}\n" ##make sure we end in newline

    def get_prompt(self, role_name, **kwargs):
        cache_key = (role_name, self.platform, tuple(sorted(kwargs.items())))

        if cache_key not in self._prompt_cache:
            self._prompt_cache[cache_key] = self.generate_prompt(
                role_name, **kwargs
            )

        return self._prompt_cache[cache_key]

    def reload_profiles(self):
        self._profiles = self._load_profiles()
        self._prompt_cache.clear()

def main():
    if len(sys.argv) < 2:
        print("Usage: python prompt_generator.py [role_name]")
        sys.exit(1)

    role = sys.argv[1]
    try:
        gen = PromptGenerator()
        print(gen.generate_prompt(role))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
