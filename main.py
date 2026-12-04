"""AstrBot commands, session voices, and the Breeze Blue audition view."""

import asyncio
import base64
import json
import os
import re
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from weakref import ref

import aiohttp
from astrbot.api import AstrBotConfig, FunctionTool, ToolExecResult, logger
from astrbot.api.agents import AstrAgentContext, ContextWrapper
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Plain, Record, Reply
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star
from astrbot.api.util import get_astrbot_plugin_data_path
from astrbot.api.web import error_response, json_response, request
from mcp.types import CallToolResult

from .audio_history import MAX_BYTES, MAX_ITEMS, AudioHistory
from .breeze_client import (
    AUDIO_LIMIT,
    CHAT_FORMATS,
    MIME_TYPES,
    PREVIEW_FORMATS,
    VOICE_ID,
    VOICE_LANGUAGES,
    BreezeClient,
    BreezeError,
)
from .view_settings import SCHEMA, reload_values, settings_values, validate_patch

PLUGIN_NAME = "astrbot_plugin_breeze_blue_tts"
VOICE_TOOL_NAME = "llm_breeze_blue_tts"
VOICE_STARTED = f"{PLUGIN_NAME}.voice_started"
VOICE_REPLY_ONLY = f"{PLUGIN_NAME}.voice_reply_only"
SEGMENT_LIMIT = 1000
MAX_SEGMENTS = 3
PREVIEW_LIMIT = 300
INSTRUCTIONS_LIMIT = 500
HISTORY_SOURCES = ("preview", "command", "tool")
MIB = 1024 * 1024
BOUNDARY = re.compile(r"[。！？!?；;\n]|[.](?=\s)")
BREEZE_KEY_PATTERN = re.compile(r"\bbrz_[A-Za-z0-9_-]+\b")


def split_speech(
    text: str, segment_limit: int = SEGMENT_LIMIT, max_segments: int = MAX_SEGMENTS
) -> list[str]:
    text = text.strip()
    total_limit = segment_limit * max_segments
    if not text or len(text) > total_limit:
        raise BreezeError(f"朗读文本须为 1 至 {total_limit} 字符。")
    parts = []
    while len(text) > segment_limit:
        # Keep the remainder within the available segments even near the total limit.
        earliest = max(
            1,
            segment_limit // 2,
            len(text) - (max_segments - len(parts) - 1) * segment_limit,
        )
        end = max(
            (
                match.end()
                for match in BOUNDARY.finditer(text, earliest - 1, segment_limit)
            ),
            default=segment_limit,
        )
        parts.append(text[:end].strip())
        text = text[end:].lstrip()
    return [*parts, text] if text else parts


def require_voice(value: object) -> str:
    if not isinstance(value, str) or not VOICE_ID.fullmatch(value.strip()):
        raise BreezeError("请提供有效的音色 ID。")
    return value.strip()


def config_group(config: AstrBotConfig, name: str) -> dict:
    group = config.get(name)
    return group if isinstance(group, dict) else {}


def bounded_number[Number: (int, float)](
    settings: dict, name: str, default: Number, minimum: Number, maximum: Number
) -> Number:
    value = settings.get(name)
    valid_types = (int,) if type(default) is int else (int, float)
    if type(value) in valid_types and minimum <= value <= maximum:
        return type(default)(value)
    return default


@dataclass
class BreezeblueVoiceTool(FunctionTool[AstrAgentContext]):
    plugin: "BreezeBlueTTS | None" = None

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        **kwargs,
    ) -> ToolExecResult:
        if self.plugin is None:
            return "Voice tool is unavailable."
        return await self.plugin.voice_tool(context.context.event, **kwargs)


class BreezeBlueTTS(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.client: BreezeClient | None = None

        entries = config_group(config, "entry_points")
        self.command_enabled = entries.get("command_enabled") is not False
        self.tool_enabled = entries.get("tool_enabled") is not False

        self.settings_lock = asyncio.Lock()
        self.startup_settings = reload_values(config)

        limits = config_group(config, "text_limits")
        self.segment_chars = bounded_number(
            limits, "segment_chars", SEGMENT_LIMIT, 1, SEGMENT_LIMIT
        )
        self.max_segments = bounded_number(
            limits, "max_segments", MAX_SEGMENTS, 1, MAX_SEGMENTS
        )

        network = config_group(config, "network")
        total = bounded_number(network, "request_timeout", 120, 1, 300)
        connect = bounded_number(network, "connect_timeout", 15, 1, 300)
        self.timeout = aiohttp.ClientTimeout(total=total, connect=min(connect, total))
        self.trust_env = network.get("trust_env") is not False
        self.synthesis_slots = asyncio.Semaphore(
            bounded_number(network, "concurrency", 2, 1, 8)
        )

        archive = config_group(config, "audio_history")
        sources = archive.get("sources")
        self.history_sources = (
            tuple(source for source in HISTORY_SOURCES if source in sources)
            if isinstance(sources, list)
            else HISTORY_SOURCES
        )
        self.history = AudioHistory(
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "audio_history",
            max_items=bounded_number(archive, "max_items", MAX_ITEMS, 1, 500),
            max_bytes=(
                bounded_number(archive, "max_mib", MAX_BYTES // MIB, 8, 2048) * MIB
            ),
        )
        diagnostics = config_group(config, "diagnostics")
        self.log_tool_content = diagnostics.get("log_tool_content") is not False
        if self.tool_enabled:
            self.register_voice_tool()
        plugin = type(self)
        for path, handler, method in (
            ("state", plugin.web_state, "GET"),
            ("voices", plugin.web_voices, "GET"),
            ("preview", plugin.web_preview, "POST"),
            ("history", plugin.web_history, "GET"),
            ("history/audio", plugin.web_history_audio, "GET"),
            ("settings", plugin.web_settings, "GET"),
            ("settings/save", plugin.web_save_settings, "POST"),
            ("default-voice", plugin.web_default_voice, "POST"),
        ):
            context.register_web_api(
                f"/{PLUGIN_NAME}/{path}",
                self.web_callback(handler),
                [method],
                "Breeze Blue TTS",
            )

    def register_voice_tool(self) -> None:
        self.context.add_llm_tools(
            BreezeblueVoiceTool(
                name=VOICE_TOOL_NAME,
                description=(
                    "当需要用语音回复时，用 text 提交这轮要对用户说的完整回复。"
                    "Breeze Blue TTS 在后台生成并发送语音。每轮只调用一次。"
                    "直接调用工具，不要先发文字。调用后结束本轮，不要复述、确认或发送状态。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": (
                                "本轮要朗读的完整口语回复。使用 Breeze TTS 2 Multilingual 时，可在正文中"
                                "需要发声的位置加入音频标签。按朗读语言选用官方原拼写，同一次调用使用同一语言的标签。"
                                "中文使用英文半角方括号，如[叹气] 总算忙完了。英文使用英文半角圆括号。\n"
                                "下列每行的中文和英文标签按顺序对应同一种声音。\n"
                                "笑声：[笑] [轻笑] [咯咯笑] / (laughs) (chuckles) (giggles)\n"
                                "哭泣和疼痛：[哭声] [抽泣] [呜咽] [呻吟] [哀号] / "
                                "(crying) (sobs) (whimpers) (groans) (moans)\n"
                                "呼吸：[叹气] [惊呼] [吸气] [呼气] [喘息] / "
                                "(sighs) (gasps) (inhales) (exhales) (breathing heavily)\n"
                                "发声方式：[耳语] [喊叫] [惨叫] [唱歌] [哼歌] [结巴] [停顿] / "
                                "(whispers) (shouts) (screams) (singing) (humming) (stutters) (pause)\n"
                                "喉鼻音：[清嗓] [咳嗽] [吸鼻子] / (clears throat) (coughs) (sniffs)\n"
                                "口腔音：[咂嘴] [啧嘴] / (smacks lips) (clicks tongue)\n"
                                "生理反射：[打哈欠] [打喷嚏] [打嗝] [打饱嗝] [吞咽] [干呕] / "
                                "(yawns) (sneezes) (hiccups) (burps) (gulps) (gags)\n"
                                "反应声：[闷哼] [冷笑] [哼鼻子] / (grunts) (scoffs) (snorts)\n"
                                "没有准确拼写时可提交普通正文，并用 instructions 描述需要的表演效果。"
                            ),
                            "minLength": 1,
                            "maxLength": self.segment_chars * self.max_segments,
                        },
                        "instructions": {
                            "type": "string",
                            "description": "用与回复相同的语言描述语气、情绪或语速。",
                            "maxLength": INSTRUCTIONS_LIMIT,
                        },
                    },
                    "required": ["text"],
                },
                is_background_task=True,
                plugin=self,
            )
        )

    def web_callback(self, handler):
        # AstrBot 4.30 replaces routes on registration and offers no unregister API.
        instance = ref(self)

        async def callback():
            plugin = instance()
            if plugin is None or plugin.client is None:
                return error_response("语音服务尚未就绪或已停用。", status_code=503)
            return await handler(plugin)

        return callback

    async def initialize(self):
        """初始化 Breeze Blue HTTP 客户端并记录配置状态。"""
        try:
            await asyncio.to_thread(self.history.prune)
        except OSError as exc:
            logger.warning("Could not prune audio history (error=%s)", type(exc).__name__)
        self.client = BreezeClient(
            aiohttp.ClientSession(timeout=self.timeout, trust_env=self.trust_env)
        )
        logger.info(
            "Breeze Blue TTS initialized (api_key_configured=%s, default_voice_configured=%s)",
            bool(self.api_key()),
            bool(self.default_voice()),
        )

    async def terminate(self):
        """停用插件的 Web 接口并关闭 Breeze Blue HTTP 客户端。"""
        client, self.client = self.client, None
        if client is not None:
            await client.session.close()
            logger.info("Breeze Blue TTS stopped")

    @property
    def api(self) -> BreezeClient:
        if self.client is None:
            raise BreezeError("语音服务尚未就绪，请稍后再试。", 503)
        return self.client

    def api_key(self) -> str:
        configured = str(self.config.get("api_key") or "").strip()
        return configured or os.environ.get("BREEZE_API_KEY", "").strip()

    def default_voice(self) -> str:
        return str(self.config.get("voice_id") or "").strip()

    @property
    def chat_format(self) -> str:
        value = config_group(self.config, "output").get("chat_format")
        return value if value in CHAT_FORMATS else "wav"

    @property
    def preview_format(self) -> str:
        value = config_group(self.config, "output").get("preview_format")
        return value if value in PREVIEW_FORMATS else "mp3"

    @property
    def preview_chars(self) -> int:
        limits = config_group(self.config, "text_limits")
        return bounded_number(limits, "preview_chars", PREVIEW_LIMIT, 1, SEGMENT_LIMIT)

    def speech_payload(self, text: str, instructions: str = "") -> dict:
        if not isinstance(instructions, str):
            raise BreezeError("表演指令须为文本。")
        instructions = (
            instructions.strip() or str(self.config.get("instructions") or "").strip()
        )
        if len(instructions) > INSTRUCTIONS_LIMIT:
            raise BreezeError(f"表演指令须在 {INSTRUCTIONS_LIMIT} 字符以内。")
        payload = {"text": text}
        language = str(self.config.get("language_code") or "").strip().lower()
        if language:
            if not re.fullmatch("[a-z]{2}", language):
                raise BreezeError("合成语言须填写两字母语言代码，例如 zh。")
            payload["language_code"] = language
        model = str(self.config.get("model_id") or "").strip()
        if model:
            payload["model_id"] = model

        settings = config_group(self.config, "voice_settings")
        voice_settings = {}
        speed = bounded_number(settings, "speed", 1.0, 0.5, 2.0)
        volume = bounded_number(settings, "volume", 1.0, 0.01, 2.0)
        if speed != 1.0:
            voice_settings["speed"] = speed
        if volume != 1.0:
            voice_settings["volume"] = volume
        boost = settings.get("speaker_boost")
        if boost in ("enabled", "disabled"):
            voice_settings["use_speaker_boost"] = boost == "enabled"
        if instructions:
            payload["instructions"] = instructions
            voice_settings["guidance_scale"] = bounded_number(
                settings, "guidance_scale", 4.0, 1.0, 10.0
            )
        if voice_settings:
            payload["voice_settings"] = voice_settings
        return payload

    async def archive_audio(
        self,
        audio: bytes,
        source: str,
        voice: str,
        output: str,
        part: int = 1,
        parts: int = 1,
    ) -> bool:
        try:
            await asyncio.to_thread(
                self.history.save, audio, source, voice, output, part, parts
            )
        except OSError as exc:
            logger.error(
                "Audio archive failed (source=%s, part=%d/%d, error=%s)",
                source,
                part,
                parts,
                type(exc).__name__,
            )
            return False
        logger.debug("Audio archived (source=%s, part=%d/%d)", source, part, parts)
        return True

    async def synthesize_audio(
        self,
        key: str,
        voice: str,
        payload: dict,
        output: str,
        *,
        source: str,
        part: int = 1,
        parts: int = 1,
    ) -> tuple[bytes, bool | None]:
        started = perf_counter()
        codec = output.partition("_")[0]
        limit = 2 * MIB if source == "preview" and codec == "mp3" else AUDIO_LIMIT
        try:
            audio = await self.api.synthesize(key, voice, payload, output, limit=limit)
        except BreezeError as exc:
            logger.warning(
                "Synthesis failed (source=%s, part=%d/%d, status=%d, upstream_status=%s, elapsed_ms=%d): %s",
                source,
                part,
                parts,
                exc.status,
                exc.upstream_status,
                (perf_counter() - started) * 1000,
                exc,
            )
            raise
        logger.info(
            "Audio synthesized (source=%s, part=%d/%d, format=%s, bytes=%d, elapsed_ms=%d)",
            source,
            part,
            parts,
            output,
            len(audio),
            (perf_counter() - started) * 1000,
        )
        saved = None
        if source in self.history_sources:
            saved = await self.archive_audio(audio, source, voice, codec, part, parts)
        return audio, saved

    async def send_speech(
        self,
        event: AstrMessageEvent,
        text: str,
        instructions: str = "",
        *,
        source: str,
    ) -> int:
        if not isinstance(text, str):
            raise BreezeError("朗读内容须为文本。")
        segments = split_speech(text, self.segment_chars, self.max_segments)
        override = await self.get_kv_data(f"voice:{event.unified_msg_origin}", "")
        selected = override or self.default_voice()
        if not selected:
            raise BreezeError("请在「音色试听」设置默认音色，或为当前会话指定音色。")
        voice = require_voice(selected)
        key = self.api_key()
        payload = self.speech_payload(segments[0], instructions)
        output = self.chat_format
        if source == "tool":
            settings = payload.get("voice_settings", {})
            submission = {
                "voice_id": voice,
                "model_id": payload.get("model_id", "auto"),
                "speed": settings.get("speed", 1.0),
                "volume": settings.get("volume", 1.0),
            }
            if self.log_tool_content:
                submission["instructions"] = payload.get("instructions", "")
                submission["text"] = text
            for field, value in submission.items():
                if isinstance(value, str):
                    if key:
                        value = value.replace(key, "[REDACTED]")
                    submission[field] = BREEZE_KEY_PATTERN.sub("[REDACTED]", value)
            logger.info(
                "Voice synthesis submitted (source=tool) %s",
                json.dumps(submission, ensure_ascii=False),
            )
        records = []
        queued = perf_counter()
        async with self.synthesis_slots:
            logger.debug(
                "Synthesis slot acquired (source=%s, segments=%d, wait_ms=%d)",
                source,
                len(segments),
                (perf_counter() - queued) * 1000,
            )
            for part, segment in enumerate(segments, start=1):
                audio, _ = await self.synthesize_audio(
                    key,
                    voice,
                    {**payload, "text": segment},
                    output,
                    source=source,
                    part=part,
                    parts=len(segments),
                )
                records.append(
                    Record.fromBase64(
                        base64.b64encode(audio).decode("ascii"), text=segment
                    )
                )
        sending = perf_counter()
        for index, record in enumerate(records):
            try:
                chain = event.chain_result([record])
                if source == "tool" and event.get_platform_name() == "webchat":
                    # The original WebChat request queue may close before synthesis finishes.
                    if not await self.context.send_message(
                        event.unified_msg_origin, chain
                    ):
                        raise BreezeError("未找到可接收语音的 WebChat 会话。", 502)
                else:
                    await event.send(chain)
            except Exception as exc:
                logger.warning(
                    "Voice delivery failed (source=%s, sent=%d/%d, error=%s)",
                    source,
                    index,
                    len(records),
                    type(exc).__name__,
                )
                message = f"已发送 {index}/{len(records)} 段语音，平台发送失败。"
                raise BreezeError(message, 502) from exc
        logger.info(
            "Voice messages sent (source=%s, segments=%d, elapsed_ms=%d)",
            source,
            len(records),
            (perf_counter() - sending) * 1000,
        )
        return len(records)

    @filter.command("btts")
    async def speak(self, event: AstrMessageEvent):
        """朗读文本或被引用的消息。"""
        if not self.command_enabled:
            yield event.plain_result("朗读命令已在 Breeze Blue TTS 配置中关闭。")
            return
        parts = event.get_message_str().strip().split(maxsplit=1)
        text = parts[1] if len(parts) > 1 else ""
        if not text:
            for component in event.get_messages():
                if isinstance(component, Reply):
                    text = component.message_str or "".join(
                        part.text
                        for part in component.chain or []
                        if isinstance(part, Plain)
                    )
                    if text.strip():
                        break
        if self.config.get("command_admin_only") and not event.is_admin():
            yield event.plain_result("朗读命令仅限 AstrBot 管理员使用。")
            return
        if not text.strip():
            yield event.plain_result("发送 /btts <文本>，或引用消息后发送 /btts。")
            return
        try:
            await self.send_speech(event, text, source="command")
        except BreezeError as exc:
            yield event.plain_result(str(exc))

    @filter.command("breezevoices")
    async def voice_command(self, event: AstrMessageEvent):
        """查询音色或设置当前会话音色。"""
        parts = event.get_message_str().strip().split(maxsplit=2)
        action = parts[1].lower() if len(parts) > 1 else "show"
        value = parts[2].strip() if len(parts) > 2 else ""
        kv_key = f"voice:{event.unified_msg_origin}"
        if (
            action in {"use", "reset"}
            and self.config.get("group_voice_admin_only", True)
            and not event.is_private_chat()
            and not event.is_admin()
        ):
            yield event.plain_result("群聊音色仅由 AstrBot 管理员修改。")
            return
        try:
            if action == "show" and not value:
                override = await self.get_kv_data(kv_key, "")
                selected = override or self.default_voice() or "未设置"
                message = (
                    f"当前音色：{selected}（{'会话音色' if override else '全局默认'}）"
                )
            elif action == "list":
                data = await self.api.voices(self.api_key(), value[:120], 1, size=10)
                message = (
                    "\n".join(
                        f"{voice['name'] or '未命名'}  {voice['voice_id']}"
                        for voice in data["voices"]
                    )
                    or "未找到音色。"
                )
                if data["has_more"]:
                    message += "\n可增加搜索关键词，或在 WebUI 查看更多。"
            elif action == "use":
                voice = require_voice(value)
                await self.api.check_voice(self.api_key(), voice)
                await self.put_kv_data(kv_key, voice)
                logger.info("Session voice override saved")
                message = f"当前会话已使用音色 {voice}。"
            elif action == "reset" and not value:
                await self.delete_kv_data(kv_key)
                logger.info("Session voice override reset")
                message = "当前会话已恢复使用全局默认音色。"
            else:
                message = "用法：/breezevoices list [关键词] | use <ID> | show | reset"
        except BreezeError as exc:
            logger.warning(
                "Voice command failed (status=%d, upstream_status=%s): %s",
                exc.status,
                exc.upstream_status,
                exc,
            )
            message = str(exc)
        yield event.plain_result(message)

    @filter.on_llm_request()
    async def prepare_voice_tool(self, event: AstrMessageEvent, req: ProviderRequest):
        """在 LLM 请求前应用语音工具的权限与后台标记，并拦截语音任务完成后的重复唤醒。"""
        # The background result targets the original session and already has audio delivery.
        result = getattr(event, "tool_result", None)
        if (
            getattr(event, "source", None) == "background_task"
            and isinstance(result, tuple)
            and result
            and result[0] == VOICE_TOOL_NAME
        ):
            event.stop_event()
            return
        if req.func_tool is None:
            return
        tool = req.func_tool.get_tool(VOICE_TOOL_NAME)
        if tool is not None:
            if not self.tool_enabled or (
                self.config.get("tool_admin_only") and not event.is_admin()
            ):
                req.func_tool.remove_tool(VOICE_TOOL_NAME)
            else:
                # Some 4.30 hosts omit the flag when preparing the permitted tool.
                tool.is_background_task = True

    @filter.on_llm_tool_respond()
    async def finish_voice_reply(
        self,
        event: AstrMessageEvent,
        tool: FunctionTool,
        tool_args: dict | None,
        tool_result: CallToolResult | None,
    ) -> None:
        """收到语音工具的成功回执后，结束原 LLM 回复并标记本轮仅发送语音。"""
        if tool.name == VOICE_TOOL_NAME and tool_result and not tool_result.isError:
            event.set_extra(VOICE_REPLY_ONLY, True)
            event.stop_event()

    @filter.on_decorating_result()
    async def preserve_voice_reply(self, event: AstrMessageEvent) -> None:
        """在发送前拦截语音工具提交后产生的普通回复和后续流式内容。"""
        result = event.get_result()
        if result is None:
            return
        if event.get_extra(VOICE_REPLY_ONLY):
            event.clear_result()
            return
        stream = result.async_stream
        if stream is None:
            return

        async def stop_at_voice_reply():
            async with aclosing(stream):
                async for chain in stream:
                    # Streaming output can arrive before the host's stop watcher runs.
                    if event.get_extra(VOICE_REPLY_ONLY):
                        return
                    yield chain

        result.set_async_stream(stop_at_voice_reply())

    async def voice_tool(
        self, event: AstrMessageEvent, text: str, instructions: str = ""
    ):
        if not self.tool_enabled:
            return json.dumps(
                {"ok": False, "message": "语音工具已在 Breeze Blue TTS 配置中关闭。"},
                ensure_ascii=False,
            )
        if self.config.get("tool_admin_only") and not event.is_admin():
            return json.dumps(
                {"ok": False, "message": "语音工具仅限管理员。"}, ensure_ascii=False
            )
        if event.get_extra(VOICE_STARTED):
            logger.debug("Duplicate voice tool call ignored for the same turn")
            return json.dumps({"ok": True, "duplicate": True})
        event.set_extra(VOICE_STARTED, True)
        try:
            count = await self.send_speech(event, text, instructions, source="tool")
        except asyncio.CancelledError:
            logger.info("Voice tool cancelled (tool=%s)", VOICE_TOOL_NAME)
            raise
        except BreezeError as exc:
            logger.info(
                "Voice tool ended without finishing delivery (status=%d)", exc.status
            )
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)
        return json.dumps({"ok": True, "segments": count})

    def audition_state(self) -> dict:
        return {
            "configured": bool(self.api_key()),
            "voice_id": self.default_voice(),
            "preview_chars": self.preview_chars,
            "preview_format": self.preview_format,
        }

    async def web_state(self):
        return json_response({**self.audition_state(), "languages": VOICE_LANGUAGES})

    async def web_voices(self):
        search = request.query.get("search", "").strip()[:120]
        page = max(1, request.query.get("page", 1, type=int))
        token = request.query.get("token", "")
        language = request.query.get("language_code", "").strip().lower()
        if language and language not in VOICE_LANGUAGES:
            return error_response("请选择音色库支持的语言。", status_code=400)
        try:
            data = await self.api.voices(
                self.api_key(), search, page, size=24, token=token, language_code=language
            )
        except BreezeError as exc:
            logger.warning(
                "Web voice lookup failed (status=%d, upstream_status=%s): %s",
                exc.status,
                exc.upstream_status,
                exc,
            )
            return error_response(str(exc), status_code=exc.status)
        return json_response(data)

    async def web_preview(self):
        data = await request.json(default=None)
        if not isinstance(data, dict):
            return error_response("请提交试听文本和音色。", status_code=400)
        text = data.get("text")
        preview_chars = self.preview_chars
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= preview_chars:
            return error_response(
                f"试听文本须为 1 至 {preview_chars} 字符。", status_code=400
            )
        try:
            voice = require_voice(data.get("voice_id") or self.default_voice())
            payload = self.speech_payload(text.strip(), data.get("instructions", ""))
            key, output = self.api_key(), self.preview_format
            async with self.synthesis_slots:
                audio, saved = await self.synthesize_audio(
                    key, voice, payload, output, source="preview"
                )
        except BreezeError as exc:
            return error_response(str(exc), status_code=exc.status)
        return json_response(
            {
                "audio": base64.b64encode(audio).decode("ascii"),
                "mime": MIME_TYPES[output.partition("_")[0]],
                "history_saved": saved,
            }
        )

    async def web_history(self):
        try:
            entries = await asyncio.to_thread(self.history.entries)
        except OSError as exc:
            logger.error("Could not read audio history (error=%s)", type(exc).__name__)
            return error_response("读取生成历史失败。", status_code=500)
        return json_response({"items": entries}, headers={"Cache-Control": "no-store"})

    async def web_history_audio(self):
        item_id = request.query.get("id", "")
        try:
            audio, mime = await asyncio.to_thread(self.history.read, item_id)
        except FileNotFoundError:
            return error_response("该音频已过期或不存在。", status_code=404)
        except OSError as exc:
            logger.error("Could not read archived audio (error=%s)", type(exc).__name__)
            return error_response("读取音频失败。", status_code=500)
        return json_response(
            {"audio": base64.b64encode(audio).decode("ascii"), "mime": mime},
            headers={"Cache-Control": "no-store"},
        )

    def settings_state(self) -> dict:
        return {
            "values": settings_values(self.config),
            "api_key_saved": bool(str(self.config.get("api_key") or "").strip()),
            "reload_required": reload_values(self.config) != self.startup_settings,
            "audition": self.audition_state(),
        }

    async def web_settings(self):
        return json_response(
            {**self.settings_state(), "schema": SCHEMA}, headers={"Cache-Control": "no-store"}
        )

    async def save_settings(self, patch: dict) -> None:
        async with self.settings_lock:
            voice = patch.get("voice_id")
            if voice and voice != self.default_voice():
                key = patch.get("api_key", self.api_key()) or os.environ.get("BREEZE_API_KEY", "").strip()
                await self.api.check_voice(key, voice)
            previous = {name: self.config[name] for name in patch if name in self.config}
            updated = {
                name: {**config_group(self.config, name), **value} if isinstance(value, dict) else value
                for name, value in patch.items()
            }
            self.config.update(updated)
            try:
                self.config.save_config()
            except OSError as exc:
                self.config.update(previous)
                for name in patch.keys() - previous.keys():
                    self.config.pop(name, None)
                logger.error("Could not save TTS settings (error=%s)", type(exc).__name__)
                raise BreezeError("保存设置失败，请稍后重试。", 500) from exc

    async def web_save_settings(self):
        try:
            patch = validate_patch(await request.json(default=None))
            if patch:
                await self.save_settings(patch)
        except BreezeError as exc:
            return error_response(str(exc), status_code=exc.status)
        return json_response(self.settings_state(), headers={"Cache-Control": "no-store"})

    async def web_default_voice(self):
        data = await request.json(default=None)
        if not isinstance(data, dict):
            return error_response("请提供要保存的音色。", status_code=400)
        try:
            voice = require_voice(data.get("voice_id"))
            await self.save_settings({"voice_id": voice})
        except BreezeError as exc:
            return error_response(str(exc), status_code=exc.status)
        return json_response({"voice_id": voice})
