import os

# gateway_ext.observability 拒绝在没有自托管 Langfuse 地址时加载；测试不会真正发送
os.environ.setdefault("LANGFUSE_OTEL_HOST", "http://127.0.0.1:9")
os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-lf-test")
