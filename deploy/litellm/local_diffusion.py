"""Optional one-step diffusion worker for isolated lab acceptance. Loopback, local files only."""

import base64
import hashlib
import hmac
import io
import json
import os
import threading
import time
from pathlib import Path
from typing import Annotated

import torch
import uvicorn
from diffusers import StableDiffusionPipeline
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
lock = threading.Lock()


class Generation(BaseModel):
    model: str
    prompt: str = Field(min_length=1, max_length=512)
    n: int = Field(default=1, ge=1, le=1)


@app.post("/v1/images/generations")
def generate(
    request: Generation, authorization: Annotated[str, Header()] = ""
) -> dict[str, object]:
    secret = Path(os.environ["LOCAL_IMAGE_KEY_FILE"]).read_text().strip()
    if not secret or not hmac.compare_digest(authorization.encode(), ("Bearer " + secret).encode()):
        raise HTTPException(401)
    if request.model != os.environ["LOCAL_IMAGE_MODEL"]:
        raise HTTPException(404)
    if not lock.acquire(blocking=False):
        raise HTTPException(429)
    try:
        with torch.inference_mode():
            rendered = pipeline(
                prompt=request.prompt,
                num_inference_steps=1,
                guidance_scale=0.0,
                width=512,
                height=512,
            ).images[0]
        if all(low == high for low, high in rendered.getextrema()):
            raise HTTPException(502, "no image content")
        stream = io.BytesIO()
        rendered.save(stream, format="PNG")
        return {
            "created": int(time.time()),
            "data": [{"b64_json": base64.b64encode(stream.getvalue()).decode()}],
        }
    finally:
        lock.release()


def verify(root: Path, manifest: Path, expected: str) -> None:
    data = manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("部署清单不匹配")
    artifacts = json.loads(data)
    actual = {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()}
    if actual != set(artifacts) or not artifacts:
        raise ValueError("安装文件与清单不匹配")
    for name, digest in artifacts.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("模型文件不在安装目录中")
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise ValueError("安装文件校验失败")


if __name__ == "__main__":
    directory = Path(os.environ["LOCAL_IMAGE_DIR"])
    verify(directory, Path(os.environ["LOCAL_IMAGE_MANIFEST"]), os.environ["LOCAL_IMAGE_DIGEST"])
    torch.set_num_threads(4)
    use_mps = torch.backends.mps.is_available()
    pipeline = StableDiffusionPipeline.from_pretrained(
        str(directory),
        local_files_only=True,
        variant="fp16",
        use_safetensors=True,
        torch_dtype=torch.float16 if use_mps else torch.float32,
    ).to("mps" if use_mps else "cpu")
    pipeline.set_progress_bar_config(disable=True)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["LOCAL_IMAGE_PORT"]), access_log=False)
