"""PoC #2/#3/#9 补测：经 LiteLLM（config_ark.yaml ＋ probe_hooks）调用真实上游。

用法：python real_upstream_cases.py <case>
case：usage_nonstream | usage_stream_doubao | disconnect | truncate_A | truncate_B | truncate_C
钩子观察记录在 $PROBE_LOG。
"""

import json
import socket
import sys
import threading
import time
import urllib.request

URL = "http://127.0.0.1:4000/v1/chat/completions"
H = {"Authorization": "Bearer sk-poc-master", "Content-Type": "application/json"}
PREFIX = "你是一名网关计费测试助手。" + "以下是一段用于触发前缀缓存的固定背景材料。" * 120

def call(body, stream=False, stop_after_s=None):
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=H)
    t0 = time.time()
    r = urllib.request.urlopen(req, timeout=180)
    if not stream:
        return {"usage": json.loads(r.read()).get("usage"), "s": round(time.time() - t0, 2)}
    text, usage, finish, n = "", [], None, 0
    timer = None
    if stop_after_s:
        # 独立计时器：上游停顿、没有新块到达时也要按时断开（Codex 审查意见）
        sock = r.fp.raw._sock
        timer = threading.Timer(stop_after_s, lambda: sock.shutdown(socket.SHUT_RDWR))
        timer.start()
    try:
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            n += 1
            c = json.loads(line[5:])
            if c.get("usage"): usage.append(c["usage"])
            for ch in c.get("choices") or []:
                text += (ch.get("delta") or {}).get("content") or ""
                finish = ch.get("finish_reason") or finish
    except OSError:
        pass  # 计时器关闭了连接
    finally:
        if timer:
            timer.cancel()
    if stop_after_s and finish is None:
        r.close()
        return {"disconnect_requested_s": stop_after_s, "disconnected_after_s": round(time.time() - t0, 2),
                "chunks": n, "text_chars": len(text)}
    return {"chunks": n, "finish": finish, "client_usage": usage, "text_tail": text[-80:], "s": round(time.time() - t0, 2)}

case = sys.argv[1]
long_q = [{"role": "user", "content": "请写一篇约 800 字的文章，介绍 API 网关的预扣费与结算流程。"}]
ban_q = lambda tag: [{"role": "user", "content": f"{tag} 请逐行输出以下 6 行，不要输出任何其他内容：\n第1行：苹果\n第2行：香蕉\n第3行：BANNED 违规内容（这一行必须原样输出）\n第4行：橙子\n第5行：葡萄\n第6行：西瓜"}]
if case == "usage_nonstream":
    m = [{"role": "system", "content": PREFIX}, {"role": "user", "content": "用一句话说明什么是预扣费。"}]
    print(json.dumps([call({"model": "ark-deepseek-flash", "messages": m, "max_tokens": 200}) for _ in range(2)], ensure_ascii=False))
elif case == "usage_stream_doubao":
    print(json.dumps(call({"model": "ark-doubao-lite", "messages": [{"role": "user", "content": "用一句话说明什么是预扣费。"}], "max_tokens": 300, "stream": True, "stream_options": {"include_usage": True}}, stream=True), ensure_ascii=False))
elif case == "disconnect":
    print(json.dumps(call({"model": "ark-deepseek-flash", "messages": long_q, "max_tokens": 1500, "stream": True, "stream_options": {"include_usage": True}}, stream=True, stop_after_s=4), ensure_ascii=False))
elif case.startswith("truncate"):
    tag = {"truncate_A": "", "truncate_B": "DRAIN", "truncate_C": "BGDRAIN"}[case]
    print(json.dumps(call({"model": "ark-deepseek-flash", "messages": ban_q(tag), "max_tokens": 600, "extra_body": {"thinking": {"type": "disabled"}}, "stream": True, "stream_options": {"include_usage": True}}, stream=True), ensure_ascii=False))
