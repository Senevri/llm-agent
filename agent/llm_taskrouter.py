import fnmatch
from typing import Optional

from backend import LLMBackend
from model_catalog import get_all_models
from custom_logger import setup_logging
from llm_utils import normalize_messages

logger = setup_logging("TaskRouter", level="INFO")

class TaskRouter:
    def __init__(self, primary_backend=None, primary_model=None):
        self.available_models = get_all_models()
        self.primary_backend = primary_backend
        self.primary_model = primary_model

        self.task_default_models = {
            "backends": ["koboldcpp", "llamacpp", "ollama"],
            "models": [
                "*lfm*", "*qwen*[0-2]b*", "*ling-3*",
                "*gemma-4-e4b*", "*gemma-4-e2b*", "*pico*",
                "*edge*", "*1b*"],
        }

        self.task_defaults = {}

    def get_task_backend(self, task_name: str):
        backend = self.task_defaults.get(task_name)

        if backend is None:
            backend = self._discover_task_model()

            if backend is None and self.primary_backend is not None:
                backend = LLMBackend(self.primary_backend)
                if self.primary_model is not None:
                    backend.model = self.primary_model

            if backend is None:
                raise ValueError(f"No suitable model found for task '{task_name}'")

            if backend.endpoint is None:
                backend._get_endpoint()

            self.task_defaults[task_name] = backend

        return backend

    def _discover_task_model(self):
        for backend_name in self.task_default_models["backends"]:
            models = self.available_models.get(backend_name, [])

            for pattern in self.task_default_models["models"]:
                match = next(
                    (name for name in models if fnmatch.fnmatch(name.lower(), pattern.lower())),
                    None,
                )
                #logger.info (f"Searching for model pattern '{pattern}' in backend '{backend_name}': Found match: {match}")

                if match:
                    return LLMBackend(backend_name, model=match)

        return None

    def create(self, task: str, **kwargs):

        backend = self.get_task_backend(task)
        client, model = backend.endpoint.get_client()
        logger.info(f"Using backend '{backend.backend}' with model '{model}' for task '{task}'")
        if "reasoning_effort" in kwargs and backend.backend == "aihorde":
            kwargs.pop("reasoning_effort", None)

        messages = kwargs.pop("messages", [])
        messages = normalize_messages(messages, backend.backend)
        return client.chat.completions.create(messages=messages, model=model, **kwargs)


def main():
    router = TaskRouter()
    task_name = "compress"
    backend = router.get_task_backend(task_name)
    print(f"Task '{task_name}' is assigned to backend '{backend.backend}' with model '{backend.model}'")
    response = router.create("compress", messages=[{"role": "user", "content": "Hello, world!"}],
                             reasoning_effort="none", temperature=0.5, max_tokens=100)
    print(response)
    print(response.choices[0].message.content)



if __name__ == "__main__":
    main()