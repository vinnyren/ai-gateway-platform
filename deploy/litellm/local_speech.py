"""Loopback CPU transcription with a local OpenAI Whisper checkpoint. No remote fallback."""

import hashlib
import hmac
import io
import os
import threading
import wave
from pathlib import Path
from typing import Annotated

import numpy as np
import torch
import uvicorn
import whisper
from fastapi import FastAPI, Form, Header, HTTPException, UploadFile

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
lock = threading.Lock()


@app.post("/v1/audio/transcriptions")
def transcribe(
    file: UploadFile, model: Annotated[str, Form()], authorization: Annotated[str, Header()] = ""
) -> dict[str, str]:
    expected = Path(os.environ["LOCAL_SPEECH_KEY_FILE"]).read_text().strip()
    if not expected or not hmac.compare_digest(
        authorization.encode(), ("Bearer " + expected).encode()
    ):
        raise HTTPException(401)
    if model != os.environ["LOCAL_SPEECH_MODEL"]:
        raise HTTPException(404)
    data = file.file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413)
    try:
        with wave.open(io.BytesIO(data)) as wav:
            channels, size, frequency, count, *_ = wav.getparams()
            if (
                channels not in (1, 2)
                or size != 2
                or not 8000 <= frequency <= 48000
                or not 0 < count <= frequency * 90
            ):
                raise ValueError
            frames = wav.readframes(count)
            if len(frames) != count * channels * size:
                raise ValueError
    except (ValueError, wave.Error, EOFError):
        raise HTTPException(422, "仅支持 90 秒内的 16 位 PCM WAV") from None
    samples = np.frombuffer(frames, dtype="<i2").reshape((-1, channels)).mean(axis=1) / 32768
    if frequency != 16000:
        samples = np.interp(
            np.arange(round(count * 16000 / frequency)) * frequency / 16000,
            np.arange(count),
            samples,
        )
    with lock:
        answer = app.state.recognizer.transcribe(
            samples.astype(np.float32),
            fp16=False,
            temperature=0,
            verbose=None,
            condition_on_previous_text=False,
        )
    return {"text": answer["text"].strip()}


if __name__ == "__main__":
    path = Path(os.environ["LOCAL_SPEECH_FILE"])
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != os.environ["LOCAL_SPEECH_SHA256"]:
            raise SystemExit("语音权重指纹不符")
    torch.set_num_threads(3)
    app.state.recognizer = whisper.load_model(str(path), device="cpu")
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ["LOCAL_SPEECH_PORT"]),
        access_log=False,
        limit_concurrency=4,
    )
