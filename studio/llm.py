"""One place to call OpenAI: picks the model, and adapts to what the model accepts.

Newer reasoning models refuse some classic parameters (temperature, max_tokens); if the API says so the
call is repeated without them. If the account cannot use the configured model, the fallback model is used
so the designer keeps working (the fallback is remembered for the rest of the run)."""
from __future__ import annotations

from studio.settings import settings

_unsupported: dict[str, set[str]] = {}       # model -> parameters it refused
_fallback_for: dict[str, str] = {}           # model -> model used instead
_tools_no_reasoning: set[str] = set()        # models that take function tools only with reasoning_effort 'none'


def client():
    from openai import OpenAI
    return OpenAI(api_key=settings().openai_api_key, timeout=180)


def chat_model() -> str:
    return settings().openai_model


def pro_model() -> str:
    """For the heavy jobs: reading screenshots, drawing icons."""
    return settings().openai_pro_model or settings().openai_model


def create(**kw):
    """client.chat.completions.create with model fallbacks and parameter adaptation."""
    st = settings()
    kw.setdefault("model", chat_model())
    kw["model"] = _fallback_for.get(kw["model"], kw["model"])
    if st.openai_reasoning_effort and "reasoning_effort" not in kw:
        kw["reasoning_effort"] = st.openai_reasoning_effort
    c = client()
    for _ in range(6):
        if kw.get("tools") and kw["model"] in _tools_no_reasoning:
            kw["reasoning_effort"] = "none"
        for p in _unsupported.get(kw["model"], ()):
            if p == "max_tokens" and "max_tokens" in kw:
                kw["max_completion_tokens"] = kw.pop("max_tokens")
            else:
                kw.pop(p, None)
        try:
            return c.chat.completions.create(**kw)
        except Exception as e:      # openai.BadRequestError / NotFoundError / PermissionDeniedError
            msg = str(e).lower()
            status = getattr(e, "status_code", None)
            if status == 400 and kw.get("tools") and "reasoning_effort" in msg and "'none'" in msg \
                    and kw.get("reasoning_effort") != "none":
                # Chat Completions + function tools on a reasoning model: run the tool turns without reasoning
                _tools_no_reasoning.add(kw["model"])
                continue
            bad = next((p for p in ("temperature", "max_tokens", "top_p", "response_format")
                        if p in kw and p in msg and ("unsupported" in msg or "not support" in msg or "does not support" in msg
                                                     or "invalid" in msg or "only the default" in msg)), None)
            if status == 400 and bad:
                _unsupported.setdefault(kw["model"], set()).add(bad)
                continue
            model_missing = status in (403, 404) or "model_not_found" in msg or "does not exist" in msg \
                or "do not have access" in msg
            fb = st.openai_fallback_model
            if model_missing and fb and kw["model"] != fb:
                _fallback_for[kw["model"]] = fb
                kw["model"] = fb
                continue
            raise
    raise RuntimeError("OpenAI call failed after retries")


def active(model: str) -> str:
    """The model really used for a configured one (after a fallback)."""
    return _fallback_for.get(model, model)


# ---------------------------------------------------------------- tool conversations

def uses_responses(model: str) -> bool:
    """Reasoning models (GPT-5 / GPT-6 / o-series) take function tools only on the Responses API."""
    m = model.lower()
    return m.startswith(("gpt-5", "gpt-6", "gpt-7", "o1", "o3", "o4")) and "chat-latest" not in m


def _resp_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "name": t["function"]["name"], "description": t["function"].get("description", ""),
             "parameters": t["function"]["parameters"]} for t in tools]


class Conversation:
    """A tool-using chat: one round = stream text deltas, then return the function calls.

    Uses the Responses API for reasoning models (with reasoning on) and Chat Completions otherwise.
    Text parts: ("text", str); image parts: ("image", data_url)."""

    def __init__(self, system: str, history: list[dict], user_parts: list[tuple[str, str]], tools: list[dict]):
        self.system = system
        self.tools = tools
        self.model = active(chat_model())
        self.responses = uses_responses(self.model)
        self.prev_id: str | None = None
        if self.responses:
            content = [{"type": "input_text", "text": v} if k == "text" else {"type": "input_image", "image_url": v,
                                                                              "detail": "high"} for k, v in user_parts]
            self.pending: list[dict] = [{"role": m["role"], "content": m["content"]} for m in history]
            self.pending.append({"role": "user", "content": content})
        else:
            content = [{"type": "text", "text": v} if k == "text" else {"type": "image_url", "image_url": {
                "url": v, "detail": "high"}} for k, v in user_parts]
            self.messages = [{"role": "system", "content": system}] + list(history)
            self.messages.append({"role": "user", "content": content})

    # -- one round
    def round(self, tool_choice: str = "auto", tools: bool = True):
        """Generator: yields text deltas; its return value is (text, [ {id, name, args} ])."""
        if self.responses:
            return (yield from self._round_responses(tool_choice, tools))
        return (yield from self._round_chat(tool_choice, tools))

    def _round_responses(self, tool_choice, tools):
        st = settings()
        kw = {"model": self.model, "instructions": self.system, "input": self.pending, "stream": True,
              "reasoning": {"effort": st.openai_reasoning_effort or "medium"}}
        if tools:
            kw["tools"] = _resp_tools(self.tools)
            kw["tool_choice"] = tool_choice
        if self.prev_id:
            kw["previous_response_id"] = self.prev_id
        c = client()
        try:
            stream = c.responses.create(**kw)
        except Exception as e:
            msg = str(e).lower()
            if "reasoning" in msg and getattr(e, "status_code", None) == 400:
                kw.pop("reasoning", None)
                stream = c.responses.create(**kw)
            elif getattr(e, "status_code", None) in (403, 404) and st.openai_fallback_model:
                # account cannot use this model: continue on the fallback with Chat Completions
                _fallback_for[chat_model()] = st.openai_fallback_model
                self._switch_to_chat()
                return (yield from self._round_chat(tool_choice, tools))
            else:
                raise
        text, calls = "", []
        for ev in stream:
            t = getattr(ev, "type", "")
            if t == "response.output_text.delta":
                text += ev.delta
                yield ev.delta
            elif t == "response.output_item.done" and getattr(ev.item, "type", "") == "function_call":
                calls.append({"id": ev.item.call_id, "name": ev.item.name, "args": ev.item.arguments or "{}"})
            elif t == "response.completed":
                self.prev_id = ev.response.id
            elif t in ("response.failed", "error"):
                err = getattr(getattr(ev, "response", None), "error", None) or getattr(ev, "message", "")
                raise RuntimeError(f"OpenAI: {getattr(err, 'message', err)}")
        self.pending = []
        return text, calls

    def _switch_to_chat(self):
        self.responses = False
        self.model = active(chat_model())
        hist = [m for m in self.pending if m.get("role") in ("user", "assistant")]
        msgs = []
        for m in hist:
            c = m["content"]
            if isinstance(c, list):
                c = [{"type": "text", "text": p["text"]} if p["type"] == "input_text" else
                     {"type": "image_url", "image_url": {"url": p["image_url"], "detail": "high"}} for p in c]
            msgs.append({"role": m["role"], "content": c})
        self.messages = [{"role": "system", "content": self.system}] + msgs

    def _round_chat(self, tool_choice, tools):
        self.messages[0]["content"] = self.system
        kw = {"model": self.model, "messages": self.messages, "temperature": 0.2, "stream": True}
        if tools:
            kw["tools"] = self.tools
            kw["tool_choice"] = tool_choice
        stream = create(**kw)
        text, calls = "", {}
        for chunk in stream:
            if not chunk.choices:
                continue
            d = chunk.choices[0].delta
            if d.content:
                text += d.content
                yield d.content
            for tc in d.tool_calls or []:
                c = calls.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                c["id"] = tc.id or c["id"]
                if tc.function and tc.function.name:
                    c["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    c["args"] += tc.function.arguments
        calls_l = list(calls.values())
        if calls_l:
            self.messages.append({"role": "assistant", "content": text or None, "tool_calls": [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                for c in calls_l]})
        elif text:
            self.messages.append({"role": "assistant", "content": text})
        self._last_text = text
        return text, calls_l

    # -- feeding back
    def tool_result(self, call_id: str, result: str) -> None:
        if self.responses:
            self.pending.append({"type": "function_call_output", "call_id": call_id, "output": result})
        else:
            self.messages.append({"role": "tool", "tool_call_id": call_id, "content": result})

    def note(self, text: str) -> None:
        """An instruction from the app between rounds."""
        if self.responses:
            self.pending.append({"role": "developer", "content": text})
        else:
            self.messages.append({"role": "system", "content": text})


def complete_json(system: str, parts: list[tuple[str, str]], model: str | None = None,
                  max_tokens: int = 16000, effort: str = "medium") -> str:
    """One-shot JSON answer (no tools), text + images. Responses API for reasoning models."""
    st = settings()
    model = active(model or pro_model())
    if uses_responses(model):
        content = [{"type": "input_text", "text": v} if k == "text" else
                   {"type": "input_image", "image_url": v, "detail": "high"} for k, v in parts]
        kw = {"model": model, "instructions": system, "input": [{"role": "user", "content": content}],
              "text": {"format": {"type": "json_object"}}, "max_output_tokens": max_tokens,
              "reasoning": {"effort": st.openai_reasoning_effort or effort}}
        c = client()
        for _ in range(3):
            try:
                r = c.responses.create(**kw)
                out = getattr(r, "output_text", None) or ""
                if not out:
                    raise RuntimeError(f"empty answer (status {getattr(r, 'status', '?')}, "
                                       f"{getattr(getattr(r, 'incomplete_details', None), 'reason', '')})")
                return out
            except Exception as e:
                msg = str(e).lower()
                code = getattr(e, "status_code", None)
                if code == 400 and "reasoning" in msg and "reasoning" in kw:
                    kw.pop("reasoning"); continue
                if code == 400 and "format" in msg and "text" in kw:
                    kw.pop("text"); continue
                if code in (403, 404) and st.openai_fallback_model and model != st.openai_fallback_model:
                    _fallback_for[model] = st.openai_fallback_model
                    return complete_json(system, parts, st.openai_fallback_model, max_tokens, effort)
                raise
    content = [{"type": "text", "text": v} if k == "text" else
               {"type": "image_url", "image_url": {"url": v, "detail": "high"}} for k, v in parts]
    r = create(model=model, temperature=0.3, max_tokens=max_tokens, response_format={"type": "json_object"},
               messages=[{"role": "system", "content": system}, {"role": "user", "content": content}])
    return r.choices[0].message.content or ""
