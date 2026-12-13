"""生成压测用的假上游 Deployment/Service 与压测 Job（由 run.sh 调用）。

标准输入：``kubectl get deploy -l ...component=litellm -o json`` 的输出。
镜像、拉取凭据、安全上下文、master key 与 Valkey 连接都取自该 LiteLLM Deployment，
所以无论 Valkey 是内置还是外部实例都适用。
输出：多文档 YAML（JSON 是合法的 YAML）。
"""

import json
import os
import shlex
import sys
from typing import Any

# 压测 Job 需要的 LiteLLM 环境变量；顺序要保留：GATEWAY_VALKEY_URL 里的 $(VALKEY_PASSWORD)、
# $(VALKEY_SENTINEL_PASSWORD)（Sentinel 模式）引用前者
COPIED_ENV = (
    "LITELLM_MASTER_KEY",
    "VALKEY_PASSWORD",
    "VALKEY_SENTINEL_PASSWORD",
    "GATEWAY_VALKEY_URL",
)
LABELS = {"app.kubernetes.io/part-of": "gateway-loadtest"}


def env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def build(deploy: dict[str, Any]) -> list[dict[str, Any]]:
    pod = deploy["spec"]["template"]["spec"]
    container = pod["containers"][0]
    image = container["image"]
    port = container["ports"][0]["containerPort"]
    litellm_url = f"http://{deploy['metadata']['name']}:{port}"
    copied = [e for e in container.get("env", []) if e["name"] in COPIED_ENV]
    common_pod: dict[str, Any] = {
        "securityContext": pod.get("securityContext", {}),
        "volumes": [
            {"name": "scripts", "configMap": {"name": "loadtest-scripts"}},
            {"name": "tmp", "emptyDir": {}},
        ],
    }
    if pod.get("imagePullSecrets"):
        common_pod["imagePullSecrets"] = pod["imagePullSecrets"]
    mounts = [
        {"name": "scripts", "mountPath": "/loadtest", "readOnly": True},
        {"name": "tmp", "mountPath": "/tmp"},
    ]
    security = container.get("securityContext", {})

    upstream_labels = {**LABELS, "app.kubernetes.io/component": "loadtest-upstream"}
    upstream_cpu = env("UPSTREAM_CPU", "2")
    upstream_args = [
        "--app-dir", "/loadtest", "--host", "0.0.0.0", "--port", "9000",
        "--workers", env("UPSTREAM_WORKERS", "2"), "--no-access-log", "--log-level", "warning",
    ]  # fmt: skip
    timing = {
        "FAKE_LATENCY_MS": env("UPSTREAM_LATENCY_MS", "200"),
        "FAKE_TTFT_MS": env("UPSTREAM_TTFT_MS", "150"),
        "FAKE_CHUNKS": env("UPSTREAM_CHUNKS", "20"),
        "FAKE_CHUNK_INTERVAL_MS": env("UPSTREAM_CHUNK_INTERVAL_MS", "20"),
    }
    upstream_env = [{"name": k, "value": v} for k, v in timing.items()]
    upstream = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "loadtest-upstream", "labels": upstream_labels},
        "spec": {
            "replicas": int(env("UPSTREAM_REPLICAS", "2")),
            "selector": {"matchLabels": upstream_labels},
            "template": {
                "metadata": {"labels": upstream_labels},
                "spec": {
                    **common_pod,
                    "containers": [
                        {
                            "name": "upstream",
                            "image": image,
                            "imagePullPolicy": container.get("imagePullPolicy", "IfNotPresent"),
                            "command": ["python", "-m", "uvicorn", "fake_upstream:app"],
                            "args": upstream_args,
                            "env": upstream_env,
                            "ports": [{"name": "http", "containerPort": 9000}],
                            "readinessProbe": {"tcpSocket": {"port": 9000}, "periodSeconds": 2},
                            "resources": {"requests": {"cpu": upstream_cpu, "memory": "256Mi"}},
                            "securityContext": security,
                            "volumeMounts": mounts,
                        }
                    ],
                },
            },
        },
    }
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "loadtest-upstream", "labels": upstream_labels},
        "spec": {
            "selector": upstream_labels,
            "ports": [{"name": "http", "port": 9000, "targetPort": "http"}],
        },
    }

    args = [
        "/loadtest/suite.py",
        "--url", litellm_url,
        "--upstream", "http://loadtest-upstream:9000/v1",
        "--scenarios", "/loadtest/scenarios.json",
    ]  # fmt: skip
    if any(e["name"] == "GATEWAY_VALKEY_URL" for e in copied):
        args += ["--valkey-url", "$(GATEWAY_VALKEY_URL)"]
    args += shlex.split(os.environ.get("SUITE_ARGS", ""))
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": "loadtest", "labels": LABELS},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": int(env("JOB_TIMEOUT", "3600")),
            "ttlSecondsAfterFinished": 86400,
            "template": {
                "metadata": {"labels": LABELS},
                "spec": {
                    **common_pod,
                    "restartPolicy": "Never",
                    "containers": [
                        {
                            "name": "loadgen",
                            "image": image,
                            "imagePullPolicy": container.get("imagePullPolicy", "IfNotPresent"),
                            "command": ["python"],
                            "args": args,
                            "workingDir": "/loadtest",
                            "env": [*copied, {"name": "PYTHONUNBUFFERED", "value": "1"}],
                            "resources": {
                                "requests": {"cpu": env("LOADGEN_CPU", "4"), "memory": "1Gi"}
                            },
                            "securityContext": security,
                            "volumeMounts": mounts,
                        }
                    ],
                },
            },
        },
    }
    return [upstream, service, job]


def main() -> None:
    data = json.load(sys.stdin)
    items = data.get("items", [data])
    if len(items) != 1:
        sys.exit(f"应恰好找到 1 个 LiteLLM Deployment，实际 {len(items)} 个")
    for doc in build(items[0]):
        print("---")
        print(json.dumps(doc, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
