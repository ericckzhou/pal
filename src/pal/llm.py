"""Local model gateways: Ollama embeddings and Ollama or OpenAI-compatible chat."""

import json
from collections.abc import Iterator
from urllib.parse import urlparse

import httpx

from .config import Settings, in_container
from .thinking import Thought, ollama_think

ALLOWED_MODELS = frozenset({"qwen3.5:4b"})
EMBED_MODELS = frozenset({"nomic-embed-text"})
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class LLMError(RuntimeError):
    pass


def stream_lines(resp: httpx.Response) -> Iterator[str]:
    # httpx decodes incrementally, but iter_lines also splits on Unicode inside JSON strings.
    resp.encoding = "utf-8"
    pending: list[str] = []
    for chunk in resp.iter_text():
        for i, part in enumerate(chunk.split("\n")):
            if i:
                yield "".join(pending).removesuffix("\r")
                pending.clear()
            if part:
                pending.append(part)
    if pending:
        yield "".join(pending).removesuffix("\r")


def record_cutoff(usage: dict, truncated: bool) -> None:
    if truncated:
        usage["truncated"] = True


def _check_openai_status(resp: httpx.Response, operation: str) -> None:
    if resp.is_success:
        return
    resp.read()
    try:
        body = resp.json()
    except ValueError:
        body = {}
    error = body.get("error", body) if isinstance(body, dict) else None
    message = (error.get("message") or error.get("detail")) if isinstance(error, dict) else error
    detail = f": {message[:200]}" if isinstance(message, str) and message else ""
    raise LLMError(f"OpenAI-compatible {operation} failed (HTTP {resp.status_code}){detail}")


def local_model_ids(models: frozenset[str] | tuple[str, ...]) -> frozenset[str]:
    # Cloud history identifies replies by these reserved IDs, not by a separate provider column.
    from .claude import MODELS

    return frozenset(models).difference(MODELS)


class OllamaGateway:
    def __init__(
        self,
        base_url: str,
        model: str,
        num_ctx: int,
        client: httpx.Client | None = None,
        embed_model: str = "nomic-embed-text",
        extra_models: frozenset[str] | tuple[str, ...] = (),
    ) -> None:
        # The owner can add locally installed models in Settings; the gateway still only talks to loopback.
        self.allowed = local_model_ids(ALLOWED_MODELS | frozenset(extra_models))
        if model not in self.allowed or embed_model not in EMBED_MODELS:
            raise ValueError(f"model {model!r} / {embed_model!r} is not on the allowlist")
        self.embed_model = embed_model
        host = urlparse(base_url).hostname
        if host not in _LOOPBACK and not (in_container() and host and "." not in host):
            # In pal's container, Ollama is the compose service "ollama": a bare name on the private Docker network.
            raise ValueError("Ollama must be reached on loopback")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self._client = client or httpx.Client(timeout=httpx.Timeout(10.0, read=300.0))

    def check_model(self, model: str | None) -> str:
        chosen = model or self.model
        if chosen not in self.allowed:
            raise LLMError(f"model {chosen!r} is not on the allowlist")
        return chosen

    def stream_chat(
        self, messages: list[dict], model: str | None = None, usage: dict | None = None, thinking: str = "off"
    ) -> Iterator[str]:
        """Yields reply text, and `Thought` chunks of reasoning when thinking is on.

        When `usage` is given it is filled with Ollama's token counts at the end.
        """
        chosen = self.check_model(model)
        body = {
            "model": chosen,
            "messages": messages,
            "stream": True,
            "think": ollama_think(chosen, thinking),
            "options": {"num_ctx": self.num_ctx},
        }
        try:
            with self._client.stream("POST", f"{self.base_url}/api/chat", json=body) as resp:
                if resp.status_code != 200:
                    resp.read()
                    raise LLMError(f"Ollama returned {resp.status_code}: {resp.text[:200]}")
                for line in stream_lines(resp):
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise LLMError(data["error"])
                    thought = data.get("message", {}).get("thinking")
                    if thought:
                        yield Thought(thought)
                    text = data.get("message", {}).get("content")
                    if text:
                        yield text
                    if data.get("done"):
                        if usage is not None:
                            usage["prompt_tokens"] = data.get("prompt_eval_count")
                            usage["completion_tokens"] = data.get("eval_count")
                            record_cutoff(usage, data.get("done_reason") == "length")
                        return
        except httpx.HTTPError as exc:
            raise LLMError(f"could not reach Ollama: {exc}") from exc

    def complete_json(self, messages: list[dict], schema: dict) -> str:
        """One non-streaming call constrained to `schema` (Ollama structured output). Returns raw text."""
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"num_ctx": self.num_ctx, "temperature": 0},
        }
        try:
            resp = self._client.post(f"{self.base_url}/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"could not reach Ollama: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"Ollama returned {resp.status_code}: {resp.text[:200]}")
        return resp.json().get("message", {}).get("content", "")

    def installed_models(self) -> list[str]:
        """Model names Ollama has on this PC (raises LLMError when Ollama is down)."""
        try:
            resp = self._client.get(f"{self.base_url}/api/tags", timeout=3.0)
        except httpx.HTTPError as exc:
            raise LLMError(f"could not reach Ollama: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"Ollama returned {resp.status_code}")
        return sorted(m.get("name", "") for m in resp.json().get("models", []) if m.get("name"))

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Unit-length 768-d vectors. Callers add nomic's 'search_query: ' / 'search_document: ' prefixes."""
        try:
            resp = self._client.post(
                f"{self.base_url}/api/embed", json={"model": self.embed_model, "input": texts, "truncate": True}
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"could not reach Ollama: {exc}") from exc
        if resp.status_code != 200:
            raise LLMError(f"Ollama returned {resp.status_code}: {resp.text[:200]}")
        vectors = resp.json().get("embeddings") or []
        if len(vectors) != len(texts):
            raise LLMError("Ollama returned the wrong number of embeddings")
        return vectors


class OpenAICompatibleGateway:
    """Loopback chat and model discovery; retrieval keeps pal's existing Ollama embeddings."""

    def __init__(
        self, base_url: str, model: str, max_tokens: int, embeddings: OllamaGateway,
        client: httpx.Client | None = None, extra_models: tuple[str, ...] = (),
        default_model: str | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _LOOPBACK
                or "@" in parsed.netloc or parsed.params or "?" in base_url or "#" in base_url):
            raise ValueError("OpenAI-compatible chat requires a loopback HTTP(S) URL without credentials or query")
        self.base_url = base_url.rstrip("/")
        self.base_allowed = frozenset({default_model or model})
        if local_model_ids(self.base_allowed | {model}) != self.base_allowed | {model}:
            raise ValueError("That local model ID is reserved for Claude")
        self.allowed = local_model_ids(self.base_allowed | frozenset(extra_models))
        self.model = model
        self.check_model(model)
        self.max_tokens = max_tokens
        self._embeddings = embeddings
        self._client = client or httpx.Client(timeout=httpx.Timeout(10.0, read=300.0), trust_env=False)

    def check_model(self, model: str | None) -> str:
        chosen = model or self.model
        if chosen not in self.allowed:
            raise LLMError(f"model {chosen!r} is not on the allowlist")
        return chosen

    def stream_chat(
        self, messages: list[dict], model: str | None = None, usage: dict | None = None, thinking: str = "off"
    ) -> Iterator[str]:
        body = {
            "model": self.check_model(model), "messages": messages, "max_tokens": self.max_tokens,
            "reasoning_effort": "none" if thinking == "off" else thinking,
            "stream": True, "stream_options": {"include_usage": True},
        }
        try:
            with self._client.stream("POST", f"{self.base_url}/chat/completions", json=body,
                                     follow_redirects=False) as resp:
                _check_openai_status(resp, "chat request")
                for line in stream_lines(resp):
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    data = json.loads(payload)
                    if data.get("error"):
                        raise LLMError("OpenAI-compatible chat returned a stream error")
                    counts = data.get("usage")
                    if usage is not None and counts:
                        usage.update(prompt_tokens=counts.get("prompt_tokens"),
                                     completion_tokens=counts.get("completion_tokens"))
                    if choices := data.get("choices"):
                        if usage is not None:
                            record_cutoff(usage, choices[0].get("finish_reason") == "length")
                        delta = choices[0].get("delta") or {}
                        if thought := delta.get("reasoning_content"):
                            yield Thought(thought)
                        if text := delta.get("content"):
                            yield text
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible chat request failed: {exc}") from exc
        except (ValueError, AttributeError, TypeError, KeyError, IndexError) as exc:
            raise LLMError("Invalid OpenAI-compatible chat response") from exc
        raise LLMError("Incomplete OpenAI-compatible chat response (missing [DONE])")

    def complete_json(self, messages: list[dict], schema: dict) -> str:
        # Strata's JSON schema dialect requires an object root; pal's callers also use arrays.
        wrap = schema.get("type") == "array"
        if wrap:
            schema = {"type": "object", "properties": {"result": schema},
                      "required": ["result"], "additionalProperties": False}
            note = "\n\nFor the response format, place the requested array inside the JSON object's result field."
            messages = [{**m, "content": m["content"] + note} if i == len(messages) - 1 else m
                        for i, m in enumerate(messages)]
        body = {
            "model": self.model, "messages": messages, "max_tokens": self.max_tokens,
            "stream": False, "reasoning_effort": "none", "temperature": 0,
            "response_format": {"type": "json_schema", "json_schema": {"name": "pal_output", "schema": schema}},
        }
        try:
            resp = self._client.post(f"{self.base_url}/chat/completions", json=body, follow_redirects=False)
            _check_openai_status(resp, "structured request")
            choice = resp.json()["choices"][0]
            if choice.get("finish_reason") == "length":
                raise LLMError("Structured output was cut off at the reply budget.")
            text = choice["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise LLMError("OpenAI-compatible backend returned no structured output")
            if wrap:
                result = json.loads(text)["result"]
                if not isinstance(result, list):
                    raise LLMError("OpenAI-compatible structured response is missing its result array")
                return json.dumps(result, ensure_ascii=False)
            return text
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible structured request failed: {exc}") from exc
        except (ValueError, AttributeError, TypeError, KeyError, IndexError) as exc:
            raise LLMError("Invalid OpenAI-compatible structured response") from exc

    def installed_models(self) -> list[str]:
        try:
            resp = self._client.get(f"{self.base_url}/models", timeout=3.0, follow_redirects=False)
            _check_openai_status(resp, "model discovery")
            return sorted({m["id"] for m in resp.json()["data"] if isinstance(m.get("id"), str) and m["id"]})
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible model discovery failed: {exc}") from exc
        except (ValueError, AttributeError, TypeError, KeyError) as exc:
            raise LLMError("Invalid OpenAI-compatible model list") from exc

    def embeddings_up(self) -> bool:
        try:
            self._embeddings.installed_models()  # Ollama /api/tags, 3 s timeout
        except (LLMError, ValueError, AttributeError, TypeError):
            return False
        return True

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._embeddings.embed(texts)


def local_gateway(settings: Settings) -> OllamaGateway | OpenAICompatibleGateway:
    if settings.openai_base_url:
        embeddings = OllamaGateway(settings.ollama_url, Settings.chat_model, settings.num_ctx)
        return OpenAICompatibleGateway(
            settings.openai_base_url, settings.chat_model, settings.answer_reserve, embeddings,
            extra_models=settings.extra_models, default_model=settings.openai_model,
        )
    return OllamaGateway(settings.ollama_url, settings.chat_model, settings.num_ctx, extra_models=settings.extra_models)
