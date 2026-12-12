"""PoC #2 补测：直连真实上游，记录原始 usage 字段（不经 LiteLLM）。

用法：UPSTREAM_API_KEY=... python upstream_usage.py ark deepseek-v4-1-flash-261017
云端会话里密钥由代理注入，UPSTREAM_API_KEY 可不设。
"""

import json
import os
import ssl
import sys
import time
import urllib.request

CTX = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE"))
KEY = os.environ.get("UPSTREAM_API_KEY", "proxy-injected")
BASES = {"ark": "https://ark.cn-beijing.volces.com/api/coding/v3",
         "qianfan": "https://qianfan.baidubce.com/v2/tokenplan/personal"}
# Long, fixed prefix so the second identical call can hit the prefix cache.
PREFIX = "你是一名网关计费测试助手。" + "以下是一段用于触发前缀缓存的固定背景材料。" * 120

def post(provider, body, stream=False):
    req = urllib.request.Request(BASES[provider] + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, context=CTX, timeout=120) as r:
        if not stream:
            return json.loads(r.read()), time.time() - t0
        usage_chunks, first, n = [], None, 0
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            n += 1
            if first is None: first = time.time() - t0
            c = json.loads(line[5:])
            if c.get("usage"): usage_chunks.append(c["usage"])
        return {"chunks": n, "ttft_s": round(first or 0, 2), "usage_chunks": usage_chunks}, time.time() - t0

def run(provider, model):
    msgs = [{"role": "system", "content": PREFIX}, {"role": "user", "content": "用一句话说明什么是预扣费。"}]
    out = {}
    for i in (1, 2):
        try:
            r, dt = post(provider, {"model": model, "messages": msgs, "max_tokens": 200})
            out[f"nonstream_{i}"] = {"usage": r.get("usage"), "s": round(dt, 2)}
        except Exception as e:
            out[f"nonstream_{i}"] = f"ERROR {e}"
    for opts in ({"include_usage": True}, None):
        key = "stream_include_usage" if opts else "stream_no_usage_opt"
        body = {"model": model, "messages": msgs, "max_tokens": 200, "stream": True}
        if opts: body["stream_options"] = opts
        try:
            r, dt = post(provider, body, stream=True)
            out[key] = r
        except Exception as e:
            out[key] = f"ERROR {e}"
    return out

if __name__ == "__main__":
    provider, model = sys.argv[1], sys.argv[2]
    print(json.dumps({"provider": provider, "model": model, **run(provider, model)}, ensure_ascii=False, indent=1))
