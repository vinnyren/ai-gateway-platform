"""图片和音频只使用专用模型。每张图片、每个开始的音频秒各记一个输入计价单位。"""

import io
import wave
from typing import Any

MODES = {
    "image_generation": "image_generation",
    "aimage_generation": "image_generation",
    "transcription": "audio_transcription",
    "atranscription": "audio_transcription",
}
FIELD = "gw_media_units"


def seconds(file: Any) -> int:
    if not isinstance(file, io.BytesIO) or len(file.getbuffer()) > 20 * 1024 * 1024:
        raise ValueError("请上传不超过 20 MiB 的 PCM WAV 文件")
    try:
        with wave.open(io.BytesIO(file.getvalue()), "rb") as audio:
            rate, frames = audio.getframerate(), audio.getnframes()
            if (
                audio.getnchannels() not in (1, 2)
                or audio.getsampwidth() != 2
                or not 8000 <= rate <= 48000
                or not 1 <= frames <= 300 * rate
                or len(pcm := audio.readframes(frames)) != 2 * frames * audio.getnchannels()
            ):
                raise ValueError(
                    "音频需为完整的单声道或双声道 16 位 PCM WAV，8–48 kHz，最长 300 秒"
                )
            # 只将经计量的 PCM 帧发送给上游，丢弃额外数据段和原文件名。
            file.seek(0)
            file.truncate()
            with wave.open(file, "wb") as canonical:
                canonical.setparams(audio.getparams())
                canonical.writeframes(pcm)
            file.seek(0)
            file.name = "speech.wav"
            return (frames + rate - 1) // rate
    except (wave.Error, EOFError) as exc:
        raise ValueError("无法读取音频，请提供有效的 PCM WAV 文件") from exc


def normalize(data: dict[str, Any], mode: str, limit: int | None) -> int:
    if data.get("stream") not in (None, False, "false", "0") or data.get("extra_body"):
        raise ValueError("图片与转写仅支持非流式调用，请移除扩展正文")
    data.pop("stream", None)
    if mode == "image_generation":
        count = data.get("n", 1)
        prompt = data.get("prompt")
        if type(count) is not int or not 1 <= count <= 10:
            raise ValueError("每次生成张数 n 必须为 1 至 10 的整数")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8192:
            raise ValueError("请填写不超过 8192 个字符的图片提示词")
    else:
        if data.get("response_format", "json") != "json":
            raise ValueError("转写请使用默认 JSON 格式，以便审核输出")
        count = seconds(data.get("file"))
    if limit and count > limit:
        raise ValueError(f"本模型单次最多接受 {limit} 个计量单位")
    return count


def clear(data: dict[str, Any]) -> None:
    for key in ("metadata", "litellm_metadata"):
        if isinstance(meta := data.get(key), dict):
            meta.pop(FIELD, None)


def stamp(data: dict[str, Any], count: int) -> None:
    if not isinstance(data.get("metadata"), dict):
        data["metadata"] = {}
    data["metadata"][FIELD] = count
    if isinstance(meta := data.get("litellm_metadata"), dict):
        meta[FIELD] = count


def units(data: dict[str, Any]) -> int | None:
    meta = data.get("metadata")
    value = meta.get(FIELD) if isinstance(meta, dict) else None
    return value if type(value) is int and 1 <= value <= 300 else None


def image_count(response: Any, limit: int) -> int:
    images = response.get("data") if isinstance(response, dict) else getattr(response, "data", None)
    if not isinstance(images, list):
        return 0

    def valid(item: Any) -> bool:
        return any(
            isinstance(value, str) and bool(value)
            for key in ("url", "b64_json")
            if (value := item.get(key) if isinstance(item, dict) else getattr(item, key, None))
        )

    return min(limit, sum(valid(item) for item in images))
