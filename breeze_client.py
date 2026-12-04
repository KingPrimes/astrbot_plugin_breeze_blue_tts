"""HTTP client for the Breeze Blue Developer API."""

import asyncio
import json
import re
from urllib.parse import quote

import aiohttp

VOICE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
AUDIO_LIMIT = 8 * 1024 * 1024
MIME_TYPES = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "opus": "audio/ogg",
}
CHAT_FORMATS = (
    "wav", "wav_24000", "mp3", "mp3_24000_64", "mp3_24000_96",
    "mp3_24000_128", "mp3_24000_160",
)
PREVIEW_FORMATS = (*CHAT_FORMATS, "flac", "flac_24000", "aac", "aac_24000_128", "opus")
VOICE_LANGUAGES = (
    "af ar bg bn bs ca cs da de el en es et eu fa fi fr gl he hi hu id is it ja kn ko "
    "lt mr ms ne nl no pl pt ro ru sk sl sq sv sw ta te th tl tr uk ur vi zh"
).split()
ERRORS = {
    400: "Breeze Blue 拒绝了请求，请检查输入。",
    401: "Breeze Blue API Key 无效或已失效。",
    402: "Breeze Blue 账户额度不足。",
    403: "Breeze Blue 拒绝访问，请检查密钥权限与账户额度。",
    404: "未找到该音色，请重新选择。",
    422: "Breeze Blue 无法处理合成参数，请检查模型、语言和文本。",
    429: "Breeze Blue 正在限流，请稍后再试。",
    503: "Breeze Blue 暂时不可用，请稍后再试。",
    504: "Breeze Blue 处理超时，请稍后再试。",
}


class BreezeError(Exception):
    def __init__(
        self, message: str, status: int = 400, *, upstream_status: int | None = None
    ):
        super().__init__(message)
        self.status = status
        self.upstream_status = upstream_status


class BreezeClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str = "https://api.breeze.blue/v1",
    ):
        self.session = session
        self.base_url = base_url

    async def _read(
        self, method: str, endpoint: str, key: str, *, limit: int, **kwargs
    ) -> tuple[bytes, str]:
        if not key:
            raise BreezeError("请先在插件配置中填写 Breeze Blue API Key。")
        try:
            async with self.session.request(
                method,
                f"{self.base_url}/{endpoint}",
                headers={"xi-api-key": key},
                allow_redirects=False,
                **kwargs,
            ) as response:
                if response.status != 200:
                    message = ERRORS.get(
                        response.status, f"Breeze Blue 请求失败（{response.status}）。"
                    )
                    delay = response.headers.get("Retry-After", "")
                    if response.status in (429, 503, 504) and re.fullmatch(
                        r"[0-9]{1,6}", delay
                    ):
                        message += f"建议等待 {delay} 秒。"
                    status = 429 if response.status == 429 else 502
                    raise BreezeError(message, status, upstream_status=response.status)
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(content) + len(chunk) > limit:
                        raise BreezeError("Breeze Blue 返回的内容过大。", 502)
                    content.extend(chunk)
                return bytes(content), response.content_type
        except asyncio.TimeoutError as exc:
            raise BreezeError("连接 Breeze Blue 超时，请稍后再试。", 504) from exc
        except aiohttp.ClientError as exc:
            raise BreezeError("无法连接 Breeze Blue，请检查网络。", 502) from exc

    async def _json(self, endpoint: str, key: str, **kwargs) -> dict:
        data, _ = await self._read(
            "GET", endpoint, key, limit=2 * 1024 * 1024, **kwargs
        )
        try:
            value = json.loads(data)
        except (UnicodeError, ValueError) as exc:
            raise BreezeError("Breeze Blue 返回了无法解析的音色信息。", 502) from exc
        if not isinstance(value, dict):
            raise BreezeError("Breeze Blue 返回了无法解析的音色信息。", 502)
        return value

    async def voices(
        self, key: str, search: str, page: int, *, size: int, token: str = "",
        language_code: str = "",
    ) -> dict:
        params = {"page_size": size}
        if search:
            params["search"] = search
        if language_code:
            params["language_code"] = language_code
        if token:
            params["next_page_token"] = token
        else:
            params["page"] = page
        data = await self._json("voices", key, params=params)
        items = data.get("voices")
        if not isinstance(items, list):
            raise BreezeError("Breeze Blue 返回了无法解析的音色列表。", 502)
        voices = []
        for item in items:
            if not isinstance(item, dict):
                continue
            voice_id = item.get("voice_id")
            if not isinstance(voice_id, str) or not VOICE_ID.fullmatch(voice_id):
                continue
            voice = {"voice_id": voice_id}
            for field in ("name", "language_code", "accent"):
                value = item.get(field)
                voice[field] = value[:120] if isinstance(value, str) else ""
            voices.append(voice)
        token = data.get("next_page_token")
        return {
            "voices": voices,
            "has_more": data.get("has_more") is True,
            "next_page_token": token if isinstance(token, str) else "",
        }

    async def check_voice(self, key: str, voice_id: str) -> None:
        data = await self._json(f"voices/{quote(voice_id, safe='')}", key)
        if data.get("voice_id") != voice_id:
            raise BreezeError("Breeze Blue 返回的音色与所选 ID 不一致。", 502)

    async def synthesize(
        self, key: str, voice_id: str, payload: dict, output: str, *, limit: int = AUDIO_LIMIT
    ) -> bytes:
        data, mime = await self._read(
            "POST",
            f"text-to-speech/{quote(voice_id, safe='')}",
            key,
            limit=limit,
            params={"delivery": "sync", "output_format": output},
            json=payload,
        )
        if not data or not (
            mime.startswith("audio/") or mime == "application/octet-stream"
        ):
            raise BreezeError("Breeze Blue 返回的内容不是可用音频。", 502)
        if output.partition("_")[0] == "wav" and (
            data[:4] != b"RIFF" or data[8:12] != b"WAVE"
        ):
            raise BreezeError("Breeze Blue 返回的 WAV 音频无效。", 502)
        return data
