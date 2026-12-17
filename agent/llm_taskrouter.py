import fnmatch
from typing import Optional

from backend import LLMBackend, OpenAI, EndpointError
from model_catalog import get_all_models
from custom_logger import setup_logging
from llm_utils import normalize_messages

logger = setup_logging("TaskRouter", level="WARNING")

# define stuff in yaml and accont for in routing
# TODO: WIP
TASK_PREFS = """
compress:
    context_length: 16384
profile_worker:
    model: *lfm3*
"""

class LazyInitBackend():
    def __init__(self, backend, model:str | list | None = None):
        self._api = None
        self.name = backend or "ollama"
        self.model = model or "*lfm3*"
        self.type = ""

    @property
    def api(self):
        if not self._api:
            try:
                self._api = LLMBackend(self.name)
            except Exception:
                self._api = None
        return self._api

    @property
    def endpoint(self):
        return self._get_endpoint()

    def get_client(self):
        self._get_endpoint() # Init magic
        return self.api.get_client()

    def _get_endpoint(self):
        if self.api and self.api.endpoint:
            return self.api.endpoint
        if self.model is not None:
            if isinstance(self.model, list):
                for m in self.model:
                    model = self.api.find_model(m)
                    if model: break
                self.model = model or None
            self.api.model = self.model or self.api.model
        self.type = self.api.type
        return self.api._get_endpoint()

    @property
    def available_models(self):
        if self.api:
            return self.api.available_models
        return []


class TaskRouter:
    def __init__(
        self,
        primary_backend=None,
        primary_model: str | None = None,
        push_output=None,
    ):
        self.primary_backend = primary_backend
        self.primary_model = primary_model
        self.post = push_output or (lambda *args, **kwargs: None)

        self.task_default_models = {
            "backends": ["koboldcpp", "llamacpp", "ollama"],
            "models": [
                "*lfm3*", "*qwen*[0-2]b*", "*ling-3*",
                "*gemma-4-e4b*", "*gemma-4-e2b*", "phi4-mini*", "*pico*",
                "*edge*", "*lfm*", "*1b*"],
        }

        # Ensure self.api is always initialized
        self.api = LazyInitBackend(primary_backend, model=primary_model)

        self.task_defaults: dict[str, LazyInitBackend | LLMBackend] = {
            "chat": self.api,
            "profile_worker": LazyInitBackend("ollama", "*lfm3*"),
            "profile_repair": LazyInitBackend("mistral", ["ministral", "codestral"])
        }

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
            if self.api and self.api.available_models:
                models = self.api.available_models.get(backend_name, []) if isinstance(self.api.available_models, dict) else [
                    m for m in self.api.available_models if fnmatch.fnmatch(m.lower(), backend_name.lower())
                ]
            else:
                logger.warning("Tried to call taskrouter without api")
                models = []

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
        client, model = backend.get_client()
        if not client or not isinstance(client, OpenAI):
            raise EndpointError(f"Could not get a valid client! {(task, client, kwargs)}")
        infomsg = f"Using backend '{backend.name}' with model '{model}' for task '{task}'"
        self.post(infomsg)
        logger.info(infomsg)
        # Vendor quirks (aihorde reasoning_effort drop, max_tokens mapping)
        # now live in APIEndpoint.completions — single choke point.
        messages = kwargs.pop("messages", [])
        endpoint = getattr(backend, "endpoint", None)
        if endpoint is None:
            # Legacy path for bare-client callers without an endpoint wrapper.
            if backend.type == "aihorde":
                kwargs.pop("reasoning_effort", None)
                if "max_tokens" in kwargs:
                    kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
            return client.chat.completions.create(
                messages=normalize_messages(messages, backend.name),
                model=model, **kwargs)
        # TODO: BATCH!
        return endpoint.completions(client, messages=messages, model=model,
                                    backend=backend.name, **kwargs)


def main():
    router = TaskRouter()
    task_name = "compress"
    backend = router.get_task_backend(task_name)
    print(f"Task '{task_name}' is assigned to backend '{backend.name}' with model '{backend.model}'")
    response = router.create("compress", messages=[{"role": "user", "content": "Hello, world!"}],
                             reasoning_effort="none", temperature=0.5, max_tokens=100)
    print(response)
    print(response.choices[0].message.content)



if __name__ == "__main__":
    main()
