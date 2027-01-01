"""Exercise the actual pal gateway at the OpenAI-compatible HTTP boundary."""

import json
from dataclasses import replace

import httpx
import pytest
from fastapi import FastAPI

from pal import claude, llm, settings_store
from pal.config import Settings
from pal.thinking import Thought

MODEL = "qwen4-35b-a3b-gsq-rco-iq3_s"
BASE = "http://127.0.0.1:8081/v1"
MESSAGES = [{"role": "user", "content": "Reply with pong"}]


def gateway(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return llm.OpenAICompatibleGateway(BASE, MODEL, 1536, llm.OllamaGateway(
        "http://127.0.0.1:11434", "qwen3.5:4b", 8192, client=client
    ), client=client)


def test_stream_reads_strata_sse_and_usage():
    def server(req):
        assert (req.method, str(req.url)) == ("POST", BASE + "/chat/completions")
        assert json.loads(req.content) == {
            "model": MODEL, "messages": MESSAGES, "max_tokens": 1536,
            "reasoning_effort": "low", "stream": True, "stream_options": {"include_usage": True},
        }
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "checking"}}]},
            {"choices": [{"delta": {"content": "pong"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 2}},
        ]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in chunks)
                              + "data: [DONE]\n\n")

    usage = {}
    thought, reply = list(gateway(server).stream_chat(MESSAGES, usage=usage, thinking="low"))
    assert isinstance(thought, Thought) and thought == "checking"
    assert reply == "pong"
    assert usage == {"prompt_tokens": 8, "completion_tokens": 2}


@pytest.mark.parametrize("provider", ["openai", "ollama", "claude"])
def test_stream_preserves_unicode_across_byte_chunks(provider):
    reply = "é\u2028one\u2029two\u0085three"
    event = {
        "openai": {"choices": [{"delta": {"content": reply}}]},
        "ollama": {"message": {"content": reply}, "done": True},
        "claude": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": reply}},
    }[provider]
    body = json.dumps(event, ensure_ascii=False)
    if provider != "ollama":
        end = "[DONE]" if provider == "openai" else '{"type":"message_stop"}'
        body = f"data: {body}\r\n\r\ndata: {end}"

    def server(req):
        return httpx.Response(200, content=(bytes([b]) for b in body.encode()))

    model = gateway(server)
    if provider == "claude":
        client = httpx.Client(transport=httpx.MockTransport(server))
        stream = claude.ClaudeGateway("test", client).stream_chat(MESSAGES, claude.MODELS[0])
    elif provider == "ollama":
        stream = model._embeddings.stream_chat(MESSAGES)
    else:
        stream = model.stream_chat(MESSAGES)
    assert list(stream) == [reply]


@pytest.mark.parametrize("field", ["content", "reasoning_content"])
def test_length_stop_survives_final_usage_event(field):
    choice = {"delta": {field: "partial"}, "finish_reason": "length"}
    body = "data: " + json.dumps({"choices": [choice]}) + '\n\ndata: {"usage":{"completion_tokens":12}}\n\ndata: [DONE]'
    usage = {}
    stream = gateway(lambda _: httpx.Response(200, text=body)).stream_chat(MESSAGES, usage=usage)
    chunk, = stream
    assert chunk == "partial" and isinstance(chunk, Thought) == (field == "reasoning_content")
    assert usage["truncated"] is True and usage["completion_tokens"] == 12


def test_ollama_length_stop():
    model = gateway(lambda _: httpx.Response(200, json={"done": True, "done_reason": "length"}))
    usage = {}
    assert list(model._embeddings.stream_chat(MESSAGES, usage=usage)) == []
    assert usage["truncated"] is True


def test_claude_token_limit():
    body = 'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"}}\n\ndata: {"type":"message_stop"}'
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body)))
    usage = {}
    assert list(claude.ClaudeGateway("test", client).stream_chat(MESSAGES, claude.MODELS[0], usage)) == []
    assert usage["truncated"] is True


def test_structured_completion_rejects_length_stop():
    choice = {"finish_reason": "length", "message": {"content": '{"ok":'}}
    model = gateway(lambda _: httpx.Response(200, json={"choices": [choice]}))
    with pytest.raises(llm.LLMError, match="budget"):
        model.complete_json(MESSAGES, {"type": "object"})


@pytest.mark.parametrize("stream", [True, False])
def test_http_error_includes_bounded_server_message(stream):
    message = "prompt is too long " + "x" * 300
    model = gateway(lambda _: httpx.Response(400, json={"error": {"message": message}}))
    with pytest.raises(llm.LLMError) as exc:
        if stream:
            list(model.stream_chat(MESSAGES))
        else:
            model.complete_json(MESSAGES, {"type": "object"})
    assert "400" in str(exc.value)
    assert message[:200] in str(exc.value) and message[:201] not in str(exc.value)


def test_structured_completion_sends_strata_json_schema():
    schema = {"type": "array", "items": {"type": "string"}}

    def server(req):
        assert req.url.path == "/v1/chat/completions"
        body = json.loads(req.content)
        assert body["response_format"] == {
            "type": "json_schema", "json_schema": {"name": "pal_output", "schema": {
                "type": "object", "properties": {"result": schema},
                "required": ["result"], "additionalProperties": False,
            }},
        }
        assert body["reasoning_effort"] == "none" and body["stream"] is False
        assert body["messages"][-1]["content"].startswith(MESSAGES[-1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"result":["pong"]}'}}]})

    assert json.loads(gateway(server).complete_json(MESSAGES, schema)) == ["pong"]


def test_structured_completion_keeps_object_schema_and_response():
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

    def server(req):
        body = json.loads(req.content)
        assert body["response_format"]["json_schema"]["schema"] == schema
        assert body["messages"] == MESSAGES
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})

    assert json.loads(gateway(server).complete_json(MESSAGES, schema)) == {"ok": True}


def test_discovery_uses_strata_but_embedding_stays_on_ollama():
    def server(req):
        if req.url.port == 8081:
            assert (req.method, req.url.path) == ("GET", "/v1/models")
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        assert (req.url.port, req.url.path) == (11434, "/api/embed")
        assert json.loads(req.content)["model"] == "nomic-embed-text"
        return httpx.Response(200, json={"embeddings": [[1.0] + [0.0] * 767]})

    model = gateway(server)
    assert model.installed_models() == [MODEL]
    assert len(model.embed(["sample"])[0]) == 768


@pytest.mark.parametrize("base", ["https://api.openai.com/v1", "http://127.0.0.1@remote.test/v1",
                                  "ftp://localhost/v1", "http://localhost/v1?x=1", "http://:@localhost/v1"])
def test_backend_rejects_remote_or_ambiguous_urls(base):
    with pytest.raises(ValueError, match="loopback"):
        llm.OpenAICompatibleGateway(base, MODEL, 1536, None)


def test_rejects_unapproved_models_and_bad_streams():
    model = gateway(lambda _: httpx.Response(200, text="data: malformed JSON\n\n"))
    with pytest.raises(llm.LLMError, match="allowlist"):
        list(model.stream_chat(MESSAGES, model="not-approved"))
    with pytest.raises(llm.LLMError, match="response"):
        list(model.stream_chat(MESSAGES))


def test_env_and_settings_reload_select_strata_without_changing_embeddings(monkeypatch):
    monkeypatch.setenv("PAL_OPENAI_BASE_URL", BASE + "/")
    monkeypatch.setenv("PAL_OPENAI_MODEL", MODEL)
    settings = Settings.from_env()
    assert settings.chat_model == MODEL
    assert settings.ollama_url == "http://127.0.0.1:11434"
    effective = settings_store.apply(settings, {"chat_model": "qwen3.5:4b"})
    assert effective.chat_model == MODEL  # old Ollama default is not approved on the new backend
    app = FastAPI()
    app.state.llm = llm.local_gateway(effective)
    settings_store.install(app, replace(effective, answer_reserve=1024))
    assert isinstance(app.state.llm, llm.OpenAICompatibleGateway)
    assert app.state.llm.model == MODEL
    assert app.state.llm.base_url == BASE
    assert app.state.llm.max_tokens == 1024


def test_returning_to_ollama_ignores_incompatible_saved_default():
    base = Settings()
    effective = settings_store.apply(base, {"chat_model": MODEL})
    model = llm.local_gateway(effective)
    assert isinstance(model, llm.OllamaGateway)
    assert model.model == base.chat_model


def test_claude_names_cannot_enter_local_model_allowlists():
    reserved = claude.MODELS[0]
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    ollama = llm.OllamaGateway("http://localhost:11434", "qwen3.5:4b", 8192, extra_models=(reserved,))
    local = llm.OpenAICompatibleGateway(BASE, MODEL, 1536, ollama, client=client, extra_models=(reserved,))
    for model in (ollama, local):
        assert reserved not in model.allowed
        with pytest.raises(llm.LLMError, match="allowlist"):
            model.check_model(reserved)
    with pytest.raises(ValueError, match="reserved"):
        llm.OpenAICompatibleGateway(BASE, reserved, 1536, ollama)
    with pytest.raises(settings_store.SettingsError, match="reserved"):
        settings_store.validate({"extra_models": [reserved]}, local.allowed, [reserved])


def test_saved_model_settings_are_scoped_but_other_settings_are_shared():
    ollama = Settings()
    strata = replace(ollama, openai_base_url=BASE, openai_model=MODEL, chat_model=MODEL)
    second_server = replace(strata, openai_base_url="http://127.0.0.1:1234/v1")
    rows = {"num_ctx": 4096}
    for base, model in ((ollama, "ollama-only"), (strata, "strata-only"), (second_server, "other-server-only")):
        rows[settings_store.storage_key(base, "chat_model")] = model
        rows[settings_store.storage_key(base, "extra_models")] = [model]
    for base, model in ((ollama, "ollama-only"), (strata, "strata-only"), (second_server, "other-server-only")):
        effective = settings_store.apply(base, settings_store.overrides_from_rows(base, rows))
        assert effective.chat_model == model
        assert effective.extra_models == (model,)
        assert effective.num_ctx == 4096


def test_accepts_previously_approved_extra_as_default_without_resending_allowlist():
    extra = "second-local-model"
    assert settings_store.validate({"chat_model": extra}, frozenset({MODEL}), [MODEL, extra], (extra,)) == {
        "chat_model": extra,
    }
    with pytest.raises(settings_store.SettingsError, match="not an allowed model"):
        settings_store.validate({"chat_model": extra, "extra_models": []}, frozenset({MODEL}), [MODEL, extra], (extra,))


def test_discovery_does_not_follow_redirects():
    def server(req):
        assert str(req.url) == BASE + "/models"
        return httpx.Response(307, headers={"location": "https://off-host.invalid/v1/models"})

    with pytest.raises(llm.LLMError, match="discovery failed"):
        gateway(server).installed_models()
