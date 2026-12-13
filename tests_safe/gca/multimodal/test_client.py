import json

import httpx
import pytest
from openai import OpenAI

from gca_engine.engagement.multimodal.client import ModelClient, ModelConfig, ModelError


def make_client(handler, **options):
    model = ModelConfig("test-model", "https://example.test/v1", "TEST_KEY", **options)
    sdk = OpenAI(
        api_key="fake",
        base_url=model.base_url,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return ModelClient(model, sdk=sdk)


def completion(content, *, finish="stop", refusal=None):
    return {
        "id": "mock",
        "model": "test-model",
        "created": 0,
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
    }


@pytest.mark.parametrize("image_count", [0, 1, 2])
def test_request(image_count):
    images = ("data:image/png;base64,dGVzdA==",) * image_count

    def handler(request):
        payload = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        assert payload["model"] == "test-model"
        assert payload["temperature"] == 0
        user_content = payload["messages"][1]["content"]
        if image_count:
            assert user_content[0]["text"] == "request"
            assert [part["image_url"]["url"] for part in user_content[1:]] == list(images)
        else:
            assert user_content == "request"
        return httpx.Response(200, json=completion('{"answer": 1}'))

    client = make_client(handler, max_images=2, temperature=0)
    assert client.complete_json("system", "request", images=images) == {"answer": 1}


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "request_rejected"),
        (429, "rate_limited"),
        (503, "server_error"),
    ],
)
def test_http_errors(status, code):
    client = make_client(lambda _: httpx.Response(status), max_retries=0)
    with pytest.raises(ModelError, match=code):
        client.complete_json("system", "request")


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (httpx.ReadTimeout, "timeout"),
        (httpx.ConnectError, "connection_error"),
    ],
)
def test_transport_error(exception, code):
    def handler(request):
        raise exception("sensitive data", request=request)

    client = make_client(handler, max_retries=0)
    with pytest.raises(ModelError, match=f"^{code}$"):
        client.complete_json("system", "request")


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (completion(None), "empty_output"),
        (completion("not JSON"), "invalid_json"),
        (completion("{}"), "invalid_output"),
        (completion(None, refusal="refused"), "refused"),
        (completion('{"answer": 1}', finish="length"), "truncated_output"),
    ],
)
def test_invalid_outputs(response, code):
    client = make_client(lambda _: httpx.Response(200, json=response))
    with pytest.raises(ModelError, match=code):
        client.complete_json("system", "request", required_fields=("answer",))


def test_no_key(monkeypatch):
    monkeypatch.delenv("TEST_KEY", raising=False)
    config = ModelConfig("test-model", "https://example.test/v1", "TEST_KEY")
    with pytest.raises(ModelError, match="missing_api_key"):
        ModelClient(config).complete_json("system", "request")


@pytest.mark.parametrize(("status", "calls"), [(503, 2), (400, 1)])
def test_retry_only_retryable_statuses(status, calls):
    received = []

    def handler(request):
        received.append(request)
        return httpx.Response(status, headers={"Retry-After": "0.001"})

    client = make_client(handler, max_retries=1)
    with pytest.raises(ModelError):
        client.complete_json("system", "request")
    assert len(received) == calls


@pytest.mark.parametrize(
    ("options", "text", "images", "code"),
    [
        ({"timeout": 0}, "request", (), "invalid_config"),
        ({"max_retries": 4}, "request", (), "invalid_config"),
        ({}, " ", (), "invalid_input"),
        ({}, "request", ("data:image/png;base64,dGVzdA==",), "unsupported_images"),
        ({"max_images": 1}, "request", ("https://example.test/photo.png",), "invalid_image"),
    ],
)
def test_rejects_invalid_input_before_transport(options, text, images, code):
    def handler(_):
        pytest.fail("Invalid input must not reach the model endpoint")

    client = make_client(handler, **options)
    with pytest.raises(ModelError) as exc:
        client.complete_json("system", text, images=images)
    assert exc.value.code == code


def test_accepts_fenced_json_object():
    response = completion('```json\n{"claims": []}\n```')
    client = make_client(lambda _: httpx.Response(200, json=response))
    assert client.complete_json("system", "request", required_fields=("claims",)) == {"claims": []}
