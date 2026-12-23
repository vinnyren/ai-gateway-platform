"""隔离 LiteLLM 与两个真实客户端的协议联试。只使用本机计算与工具回执，不触达模型厂商。"""

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

from .__main__ import _image
from .cases import Model
from .gateway import gateway


def verify() -> None:
    import httpx2
    from anthropic import Anthropic
    from openai import OpenAI

    spec = Model("sdk-test", "sdk-test", "ARK")
    vec = Model("sdk-vector", "sdk-vector", "QF", True)
    keys = {"QF": secrets.token_hex(16), "ARK": secrets.token_hex(16)}
    sent: list[dict[str, Any]] = []

    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            provider = self.path.split("/")[1]
            if (
                provider not in keys
                or self.headers.get("Authorization") != "Bearer " + keys[provider]
            ):
                self.send_error(403)
                return
            p = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if not self.path.endswith(("/embeddings", "/chat/completions")):
                self.send_error(404)
                return
            sent.append(p)
            model = p["model"]
            out: dict[str, Any] = {"model": model}
            if self.path.endswith("/embeddings"):
                vectors = []
                for idx, phrase in enumerate(p["input"]):
                    vector = [float(phrase.count(ch)) for ch in "abc"]
                    vectors.append({"index": idx, "object": "embedding", "embedding": vector})
                out.update(
                    object="list", data=vectors, usage={"prompt_tokens": 3, "total_tokens": 3}
                )
            else:
                msg: dict[str, Any] = {"role": "assistant", "content": '{"sum":5}'}
                if p.get("tools"):
                    msg.update(
                        content=None,
                        tool_calls=[
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": p["tools"][0]["function"]["name"],
                                    "arguments": "{}",
                                },
                            }
                        ],
                    )
                out.update(
                    id="chatcmpl-123",
                    created=int(time.time()),
                    object="chat.completion",
                    choices=[
                        {
                            "index": 0,
                            "message": msg,
                            "finish_reason": "tool_calls" if p.get("tools") else "stop",
                        }
                    ],
                    usage={"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11},
                )
            if p.get("stream"):
                # 分片工具参数与尾部独立用量帧，验证客户端拼接而非只读首帧。
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                base = {
                    "id": out["id"],
                    "created": out["created"],
                    "object": "chat.completion.chunk",
                    "model": model,
                }

                def send(delta: dict[str, Any], stop: str | None = None) -> None:
                    frame = base | {
                        "choices": [{"index": 0, "delta": delta, "finish_reason": stop}]
                    }
                    self.wfile.write(("data: " + json.dumps(frame) + "\n\n").encode())

                send({"role": "assistant"})
                if p.get("tools"):
                    tool_call = out["choices"][0]["message"]["tool_calls"][0]
                    tool_call["function"]["arguments"] = "{"
                    send({"tool_calls": [tool_call | {"index": 0}]})
                    send({"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]})
                    send({}, "tool_calls")
                else:
                    send({"content": '{"sum":'})
                    send({"content": "5}"})
                    send({}, "stop")
                tail = base | {"usage": out["usage"], "choices": []}
                self.wfile.write(("data: " + json.dumps(tail) + "\n\ndata: [DONE]\n\n").encode())
                return
            body = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with gateway([spec, vec], server.server_port, keys, _image()) as c:
                key = c.headers["authorization"].removeprefix("Bearer ")
                url = str(c.base_url).rstrip("/")

                def transport() -> httpx.Client:
                    return httpx.Client(trust_env=False, timeout=18)

                with OpenAI(
                    api_key=key, base_url=url + "/v1", max_retries=0, http_client=transport()
                ) as o:
                    assert {spec.route, vec.route} <= {m.id for m in o.models.list().data}
                    print("OpenAI models OK", flush=True)
                    e = o.embeddings.create(
                        model=vec.route, input=["abc", "aaa"], encoding_format="float"
                    )
                    assert [v.embedding for v in e.data] == [[1, 1, 1], [3, 0, 0]]
                    print("OpenAI embeddings OK", flush=True)
                    ans = o.chat.completions.create(
                        model=spec.route,
                        messages=[{"role": "user", "content": "2+3 JSON"}],
                        response_format={"type": "json_object"},
                    )
                    assert json.loads(ans.choices[0].message.content or "") == {"sum": 5}
                    assert (
                        sent[-1]["response_format"]["type"] == "json_object"
                        and ans.usage.total_tokens == 11
                    )
                    print("OpenAI response_format & usage OK", flush=True)
                    params = {"type": "object", "properties": {}}
                    fn = {"name": "ping", "parameters": params}
                    call = o.chat.completions.create(
                        model=spec.route,
                        messages=[{"role": "user", "content": "ping"}],
                        tools=[{"type": "function", "function": fn}],
                        tool_choice={"type": "function", "function": {"name": "ping"}},
                    )
                    assert call.choices[0].message.tool_calls[0].function.name == "ping"
                    assert sent[-1]["tool_choice"]["function"]["name"] == "ping"
                    print("OpenAI tool_choice OK", flush=True)
                    chunks = list(
                        o.chat.completions.create(
                            model=spec.route,
                            messages=[{"role": "user", "content": "2+3 JSON"}],
                            stream=True,
                            stream_options={"include_usage": True},
                            response_format={"type": "json_object"},
                        )
                    )
                    assert json.loads(
                        "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
                    ) == {"sum": 5}
                    assert any(c.choices and c.choices[0].finish_reason == "stop" for c in chunks)
                    assert chunks[-1].usage.total_tokens == 11
                    print("OpenAI JSON stream & usage OK", flush=True)
                with Anthropic(
                    api_key=key,
                    base_url=url,
                    max_retries=0,
                    http_client=httpx2.Client(trust_env=False, timeout=18),
                ) as a:
                    msg = a.messages.create(
                        model=spec.route,
                        max_tokens=32,
                        messages=[{"role": "user", "content": "2+3 JSON"}],
                    )
                    assert (
                        json.loads(msg.content[0].text) == {"sum": 5}
                        and msg.usage.output_tokens == 4
                    )
                    print("Anthropic messages & usage OK", flush=True)
                    tool = a.messages.create(
                        model=spec.route,
                        max_tokens=32,
                        messages=[{"role": "user", "content": "ping"}],
                        tools=[{"name": "ping", "description": "ping", "input_schema": params}],
                        tool_choice={"type": "tool", "name": "ping"},
                    )
                    assert tool.stop_reason == "tool_use" and tool.content[0].name == "ping"
                    assert sent[-1]["tool_choice"]["function"]["name"] == "ping"
                    print("Anthropic tool_choice OK", flush=True)
                    with a.messages.stream(
                        model=spec.route,
                        max_tokens=32,
                        messages=[{"role": "user", "content": "ping"}],
                        tools=[{"name": "ping", "description": "ping", "input_schema": params}],
                        tool_choice={"type": "tool", "name": "ping"},
                    ) as stream:
                        events = list(stream)
                        final = stream.get_final_message()
                        print(
                            "Anthropic stream",
                            final.stop_reason,
                            final.usage.input_tokens,
                            final.usage.output_tokens,
                            [e.type for e in events],
                            flush=True,
                        )
                        assert events[-1].type == "message_stop"
                        assert any(
                            e.type == "content_block_delta" and e.delta.type == "input_json_delta"
                            for e in events
                        )
                        assert final.stop_reason == "tool_use" and final.content[0].name == "ping"
                        assert final.content[0].input == {}
                        assert (final.usage.input_tokens, final.usage.output_tokens) == (7, 4)
                    print("Anthropic tool stream & usage OK", flush=True)
        finally:
            server.shutdown()


if __name__ == "__main__":
    verify()
