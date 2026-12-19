import fnmatch
import time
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
    def __init__(self, backend, model:str | list | None):
        self._api = None
        self.name = backend
        self.model = model
        self.type = ""

    @property
    def api(self):
        if not self._api:
            if isinstance(self.model, str):
                self._api = LLMBackend(self.name, self.model)
            else:
                self._api = LLMBackend(self.name)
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
                model = None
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
        self.current_task = None
        self.catalog:dict = {}
        self.last_catalog_update = 0.0

        self.task_default_models = {
            "backends": ["koboldcpp", "llamacpp", "ollama"],
            "models": [
                "*lfm3*", "*qwen*[0-2]b*", "*ling-3*",
                "*gemma-4-e4b*", "*gemma-4-e2b*", "phi4-mini*", "*pico*",
                "*edge*", "*lfm*", "*1b*"],
        }

        self.task_defaults:dict[str, LazyInitBackend | LLMBackend] = {
            "chat": LazyInitBackend(primary_backend, model = primary_model),
            "profile_repair": LazyInitBackend("mistral", ["ministral", "codestral"])
        }

    # @property
    # def api(self):
    #     return self.get_task_backend(self.current_task)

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

        if time.time() - self.last_catalog_update > 300:
            try:
                self.catalog = get_all_models() or {}
                self.last_catalog_update = time.time()
            except Exception as e:
                logger.warning("Model catalog discovery failed: %s", e)

        for backend_name in self.task_default_models["backends"]:
            models = self.catalog.get(backend_name, []) if isinstance(self.catalog, dict) else []
            if not models:
                # Fallback: probe via LazyInitBackend without caching failures globally
                probe = LazyInitBackend(backend_name, model=None)
                models = probe.available_models or []

            for pattern in self.task_default_models["models"]:
                match = next(
                    (name for name in models if fnmatch.fnmatch(name.lower(), pattern.lower())),
                    None,
                )
                if match:
                    return LazyInitBackend(backend_name, model=match)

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
