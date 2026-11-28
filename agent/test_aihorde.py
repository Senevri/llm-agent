from api_endpoint import BACKEND_MAP
# URRRUGHS

from llm_utils import discover_context_window

model = "koboldcpp/LFM3-1.7B-Q8_0.gguf"
_endpoint = BACKEND_MAP["aihorde"]()
_endpoint.model = model

print(discover_context_window(_endpoint.base_url, model=_endpoint.model, default=-1, backend="aihorde"))
print(_endpoint._discover_ctx())
exit(0)
client, model = _endpoint.get_client()


request = client.chat.completions.create(
    model = model,
    messages = [
        {"role": "user", "content": "say hello in five words"}
        ],
    max_tokens=512
)
from pprint import pprint
pprint(request)