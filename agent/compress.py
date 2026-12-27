from dataclasses import dataclass
from llm_utils import estimate_tokens, Message
from typing import List, Dict, Any, Optional
from llm_utils import _role, robust_json_extract, normalize_messages, _relative_paths_helper
import logging
from custom_logger import setup_logging
from prompt_generator import PromptGenerator, find_prompt_dir
import secrets
from pprint import pformat
from llm_taskrouter import TaskRouter
from openai import APIConnectionError, BadRequestError

TRIM_PCT = 60.0

logger = setup_logging("Compressor", colors=True, level="WARNING")
exc_logger = setup_logging("ExceptionLogger", level="ERROR")

@dataclass
class TrimPlan:
    keep: List[Dict[str, Any]]          # messages to keep verbatim
    compress: List[Dict[str, Any]]      # messages to summarize
    reason: str                         # "usage" | "forced" | "none"


PROMPT_DIR = find_prompt_dir()


# In compress.py
class Compressor:
    def __init__(self, compress_api,
                 max_context_messages: int = 10,
                 compress_threshold=60,
                 emergency_threshold=85, push_output=None):
        self.api = compress_api  # Only used for summarizer's own context_limit & backend name
        self.compress_threshold = compress_threshold
        self.emergency_threshold = emergency_threshold
        self.max_context_messages = max_context_messages
        self.prompt_gen = PromptGenerator(prompts_dir=str(PROMPT_DIR))
        self.router = TaskRouter(push_output=push_output)

    def plan(
        self,
        messages: List[Dict[str, Any]],
        *,
        usage_pct: float,
        chat_context_limit: int,
        chat_backend: str = "",
        force: bool = False,
    ) -> TrimPlan:
        limit = chat_context_limit or 8192
        messages = normalize_messages(messages, chat_backend)

        if not messages:
            return TrimPlan(keep=[], compress=[], reason="none")

        if not force and usage_pct < self.compress_threshold:
            if estimate_tokens(messages) < chat_context_limit:
                return TrimPlan(keep=list(messages), compress=[], reason="none")

        if force:
            keep = messages[:2]
            compress = messages[2:]
        else:
            budget = int(limit * (self.compress_threshold / 100) * 0.75)
            split = self._safe_split(
                messages,
                want_keep_count=max(self.max_context_messages - 1, 3),
                budget=budget,
            )
            compress, keep = list(messages[:split]), list(messages[split:])
            if not compress:
                return TrimPlan(keep=keep, compress=[], reason="none")

        return TrimPlan(
            keep=keep,
            compress=compress,
            reason="forced" if force else "usage",
        )


    def _safe_split(self, messages, want_keep_count, budget):
        """Find a safe split preserving recent history and tool-call integrity."""
        n = len(messages)
        if not n:
            return 0

        # Keep the final interaction, including trailing tool results.
        floor = n - 1
        while floor > 0 and _role(messages[floor]) == "tool":
            floor -= 1

        split = min(max(n - want_keep_count, 0), floor)

        while split < floor and estimate_tokens(messages[split:]) > budget:
            nxt = split + 1
            current = messages[split]

            if _role(current) == "assistant" and current.get("tool_calls"):
                needed = {
                    tc["id"] if isinstance(tc, dict) else tc.id
                    for tc in current["tool_calls"]
                }
                seen = set()

                while nxt < n and _role(messages[nxt]) == "tool":
                    tool_id = messages[nxt].get("tool_call_id")
                    if tool_id in needed:
                        seen.add(tool_id)
                    nxt += 1

                if seen == needed:
                    # The walk halted before consuming a tool msg (or hit n),
                    # so the group is fully joined (possibly ahead of nxt);
                    # any split >= nxt keeps it intact -> step past it.
                    # Otherwise the group straddles nxt and, since nxt <= floor
                    # here, the orphan guard can't repair it. Bail out to floor:
                    # keep the whole tail verbatim.
                    split = nxt
                    continue
                return floor

            split = min(nxt, floor)

        # Never begin the kept tail with an orphaned tool result.
        while split < floor and _role(messages[split]) == "tool":
            split += 1

        return split


    def truncate_tool_results(self, t_id, messages, max_tool_results, tool_logger):
        """Truncate tool results in-place and return the message list."""
        # generate hash
        tool_results = messages.copy()
        result_length = estimate_tokens(tool_results)
        _mtr = max_tool_results

        # msg was warning; changed to info since it _currently works_
        logger.info(
            "Tool results too long %s",
            pformat([t for t in tool_results])
            )
        if len(tool_results) <= 1:
            logger.warning("Tool results too long, but only one result: %s", tool_results)
        max_result_per_msg = _mtr // len(tool_results)
        # truncate tool results
        for i, result in enumerate(tool_results):
            result["content"] = (
                f"Tool output truncated; original: {result_length} tokens. "
                f"see {_relative_paths_helper(tool_logger.log_file)} for " # type: ignore
                f"full output. tag: {t_id}\n"
                f"{result.to_message(max_result_per_msg).get('content')}"
                )
            tool_results[i] = result
        return tool_results


    def _combine_contents_by_role(self, messages) -> List:
        # Fast path: nothing to combine
        if len(messages) < 2:
            return messages
        if not any(
            _role(a) == _role(b)
            and _role(a) in ("assistant", "user")
            and a.get("content")
            and b.get("content")
            for a, b in zip(messages, messages[1:])
        ):
            return messages

        prev_msg = messages[0].copy()
        new_msg_queue = []
        for original_msg in messages[1:]:
            msg = original_msg.copy()
            if (
                _role(msg) in ["assistant", "user"]
                and prev_msg.get("content")
                and msg.get("content")
                and _role(msg) == _role(prev_msg)
                ):
                msg["content"] = prev_msg.get("content") + "\n" + msg["content"]
                mergeables = ["tool_calls", "reasoning_content"]
                for mrg in mergeables:
                    if msg.get(mrg) or prev_msg.get(mrg):
                        logger.warning(f"--- Merging {mrg}! ---\n{msg}")
                        msg[mrg] = (prev_msg.get(mrg) or []) + (msg.get(mrg) or [])
            else:
                new_msg_queue.append(prev_msg)
            prev_msg = msg
        # append final
        new_msg_queue.append(prev_msg)
        return new_msg_queue


    def summarize(self, msgs: List[Dict[str, Any]]) -> Optional[str]:
        if not msgs:
            return None
        all_sections = [self._format_for_compression(m) for m in msgs]

        # segment the input if it exceeds the context limit, to avoid errors
        ctx_limit = self.api.context_limit or 8192
        total_tokens = estimate_tokens(all_sections)
        budget_per_segment = int(ctx_limit * 0.7)   # leave headroom for prompt + output

        compress_segments = []
        if total_tokens <= ctx_limit:
            compress_segments = [all_sections]
        else:
            cur, cur_tok = [], 0
            for section in all_sections:
                t = estimate_tokens([section])
                if t > budget_per_segment:
                    # oversized single message: can't split safely — surface it
                    logger.warning("Summarizer: single message %d tokens > segment budget %d", t, budget_per_segment)
                if cur and cur_tok + t > budget_per_segment:
                    compress_segments.append(cur)
                    cur, cur_tok = [], 0
                cur.append(section)
                cur_tok += t
            if cur:
                compress_segments.append(cur)

        # total compressed budget, split across segments
        total_budget = min(16384, 2*ctx_limit // 3)
        per_seg_budget = max(512, total_budget // len(compress_segments))

        try:
            if len(compress_segments) == 1:
                content = self.ai_compress(compress_segments[0],
                                        max_compressed_tokens=total_budget)
            else:
                content_list = []
                for i, section in enumerate(compress_segments):
                    try:
                        c = self.ai_compress(section,
                                            max_compressed_tokens=per_seg_budget,
                                            current_batch=i,
                                            num_batches=len(compress_segments))
                        if c:
                            content_list.append(c.strip())
                    except Exception as ex:
                        # logger.warning("Segment %d/%d failed, skipping: %s", i+1, len(compress_segments), ex)
                        logger.exception("Segment %d/%d failed, skipping", i + 1, len(compress_segments))
                if not content_list:
                    return None
                # consolidation: one final pass over the chunk-compressions
                content = self.ai_compress(content_list,
                                        max_compressed_tokens=total_budget)

        except Exception as ex:
            max_tokens = min(16384, ((self.api.context_limit or 8192) // 2)+1)

            if _looks_like_context_overflow(ex):
                logger.error("Trim summarizer failed: %s", ex)
            try:
                content = self.fast_llm_complete(all_sections, max_tokens=max_tokens)
                return content.strip()
            except Exception as e:
                logger.error(f"Secondary attempt failed too, {e}")
            return None
        if not isinstance(content, str) or not content.strip():
            return None
        return content.strip()

    # keep ai_compress and _format_for_compression as-is

    def ktcwf(self, messages: list):
        """Kill ToolCalls With Fire (preserving assistant text/reasoning)."""
        cleaned = []
        for message in messages:
            if message.get("role") == "tool":
                continue
            if message.get("tool_calls"):
                msg = {k: v for k, v in message.items() if k != "tool_calls"}
                if msg.get("content") or msg.get("reasoning_content"):
                    cleaned.append(msg)
                continue
            cleaned.append(message)
        return cleaned


    def ai_compress(self, sections, max_compressed_tokens=2000, current_batch=0, num_batches=1) -> str:
        logger.debug("ai_compress: sections=%s, max_compressed_tokens=%s", len(sections), max_compressed_tokens)
        if num_batches > 1:
            logger.info("Compressing batch %d/%d with %d sections", current_batch + 1, num_batches, len(sections))
            if current_batch < num_batches - 1:
                content=self.prompt_gen.generate_prompt(
                    "message_compression_batch",
                    current_batch = str(current_batch +1),
                    num_batches=str(num_batches))

            else:
                content = self.prompt_gen.generate_prompt("message_compression")
        else:
            content = self.prompt_gen.generate_prompt(
                "message_compression",
                max_tokens=str(max_compressed_tokens)
            )
        user_prompt = self.prompt_gen.generate_prompt(
            "userpr",
            {"snippets": ["user_handover"]},
            sections="\n\n".join(s for s in sections if s),
        )
        task_message = [
            Message("system", content).to_dict(),
            Message("user", user_prompt).to_dict()
        ]

        # ai_compress(): actually bound the response
        response = self.router.create(
            "compress",
            messages=task_message,
            # max_tokens=max_tokens,
            )
        return response.choices[0].message.content


    def fast_llm_complete(self, sections, temperature:float=0.4, max_tokens:int=8000) -> str:
        from backend import LLMBackend
        from openai import OpenAI
        backend = LLMBackend("mistral")
        client, model = backend.get_client()
        if not client or not isinstance(client, OpenAI):
            return ""
        content = self.prompt_gen.generate_prompt(
            "message_compression",
            max_tokens = str(max_tokens)
        )
        logger.info(f"Completing with {backend.name}/{model}")
        request = [
            {"role": "system", "content": content},
            {"role": "user", "content": "\n\n".join(sections)}
        ]
        result = client.chat.completions.create(
            messages=normalize_messages(request, "mistral"),
            model=model,
            temperature=temperature,
            max_tokens=max_tokens
            )
        return result.choices[0].message.content or ""



    def _format_for_compression(self, msg: dict) -> str:
        # In Compressor.summarize() or _format_for_compression()
        role = msg.get("role", "unknown")
        content = msg.get("content") or ""
        if role == "system" and content.startswith("[Disabled tools]:"):
            return ""  # Don't let the summarizer obey tool-enable instructions!

        if role == "tool":
            return (f"[TOOL RESULT: {msg.get('name', 'unknown')} "
                    f"(ID: {msg.get('tool_call_id')})]\n{msg.get('content') or ''}")
        lines = []
        content = msg.get("content") or ""
        if content.strip():
            lines.append(f"{role}: {content}")
        for tc in (msg.get("tool_calls") or []):
            fn = tc.get("function", {}) or {}
            lines.append(f"[TOOL CALL: {fn.get('name')} (ID: {tc.get('id')}) "
                        f"args={fn.get('arguments')}]")
        return "\n".join(lines) if lines else f"{role}: (empty)"

    def old_format_for_compression(self, msg: dict) -> str:
        if msg.get("role") == "tool":
            return f"[TOOL RESULT: {msg.get('name', 'unknown')} (ID: {msg.get('tool_call_id')})]\n{msg.get('content')}"
        return f"{msg['role']}: {msg.get('content', '')}"

    def compress_sections(self, sections):
        try:
            logger.debug((self.api.context_limit, len(sections)))

            if estimate_tokens(sections) > self.api.context_limit // 2:
                # compressor = Compressor(self.api, self.max_context_messages)
                content = self.ai_compress(sections[1:-1], max_compressed_tokens=self.api.context_limit//2)

                if content:
                    sections = [sections[0], content, sections[-1]]
                    logger.warning (f"condensed system prompt to {content}")

        except APIConnectionError:
            if self.api:
                logger.warning(f"{self.api.name}: {self.api.base_url} is not reachable")
            else:
                logger.warning("API is not reachable")
        except BadRequestError as e:
            if "max_context_length" in  str(e):
                logger.error("Could not compress; Compress model has too small a window.")
        except Exception as ex:
            logger.error(f"Fallback for exception: {ex}")
        return sections

def _looks_like_context_overflow(ex) -> bool:
    s = str(ex).lower()
    return any(k in s for k in ("context window", "context length", "maximum context", "too long", "token limit"))
