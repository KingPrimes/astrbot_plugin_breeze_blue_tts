# Breeze Blue TTS

为 AstrBot 提供 Breeze Blue 云端语音合成。通过聊天命令发送语音，让 LLM 按需语音回复，或在 WebUI 中挑选并试听音色。

**运行要求**　AstrBot **4.30.0** 或更高版本，以及一个 Breeze Blue API Key。

[快速开始](#快速开始) · [聊天命令](#聊天命令) · [插件配置](#插件配置) · [生成历史](#生成历史) · [排查问题](#排查问题)

## 快速开始

1. 将本项目放入 AstrBot 的 `data/plugins/astrbot_plugin_breeze_blue_tts/`。确认该目录下直接包含 `metadata.yaml`，然后在 AstrBot 中加载或重载插件。
2. 从插件详情页打开「Breeze Blue TTS → 设置」，填写并保存 Breeze Blue API Key。
3. 打开「音色试听」，按关键词或语言筛选音色。试听后点击「设为默认」。
4. 在聊天中发送下面的命令，确认机器人可以发送语音。

```text
/btts 你好，今天过得怎么样？
```

> [!TIP]
> 也可为 AstrBot 进程设置 `BREEZE_API_KEY` 环境变量。两处都有值时，优先使用插件配置中的密钥。

## 聊天命令

| 命令 | 用法 |
| --- | --- |
| `/btts <文本>` | 发送语音，也可引用一条消息后发送 `/btts`。 |
| `/breezevoices list [关键词]` | 搜索 Breeze Blue 音色并查看 ID。 |
| `/breezevoices use <ID>` | 为当前会话设置音色。 |
| `/breezevoices show` | 查看当前音色和来源。 |
| `/breezevoices reset` | 恢复使用全局默认音色。 |

会话音色优先于全局默认音色，由 AstrBot 的插件 KV 存储保存，重启后依然有效。群聊默认仅限 AstrBot 管理员修改会话音色。

### LLM 语音回复

支持工具调用的模型可以使用 `llm_breeze_blue_tts`。`text` 为本轮完整回复，`instructions` 可指定表演方式。AstrBot 在后台合成并发送语音，每轮只交付一次，提交和完成任务时均省略额外的 LLM 文字回复。

## 插件配置

插件配置和 WebUI 的「设置」共用一份配置。可从「设置 → 服务与默认音色」打开音色库，也可直接在插件配置中填写默认音色 ID。模型和语言留空时由 Breeze Blue 自动选择，试听和单次 LLM 工具调用均可指定表演指令。

| 配置项 | 默认值与选项 |
| --- | --- |
| 合成声音 | 语速和音量均为 `1.0`。提供表演指令时，默认强度为 `4.0`。音色相似度增强由 Breeze Blue 自动决定。 |
| 聊天入口 | `/btts` 和 LLM 语音工具均启用，可分别关闭或限制为管理员使用。 |
| 聊天音频 | 默认 `WAV`，也可选择 `MP3` 或指定编码规格。每段 `1000` 字符，每次最多 `3` 段。 |
| 网页试听 | 默认 `MP3`，也可选择 `WAV`、`FLAC`、`AAC` 或 `Ogg Opus`。每次最多 `300` 字符。 |
| 网络与并发 | 连接超时 `15` 秒，单次请求总超时 `120` 秒，最多同时合成 `2` 个任务，默认读取进程的代理环境配置。 |
| 音频归档 | 默认保存网页试听、聊天命令和 LLM 工具生成的音频，最多 `50` 段、`256 MiB`。 |
| 日志 | 默认在 LLM 工具日志中记录朗读文本和表演指令，可关闭。 |

通过 WebUI 保存后，默认音色、音频格式、合成声音和试听字符上限立即生效。聊天入口、聊天分段、网络与并发、归档和日志设置会提示重载插件。

## 生成历史

在「Breeze Blue TTS → 生成历史」按来源筛选和播放音频，并查看时间、音色和分段编号。关闭某个来源的归档后，该来源已有的记录仍可查看。

音频按段保存在 AstrBot 的 `data/plugin_data/astrbot_plugin_breeze_blue_tts/audio_history/` 下。插件重载或写入新归档时，按段数和容量上限清理较早的音频。记录附带来源、时间、音色、分段和格式等元数据，通过登录后的 AstrBot 插件接口访问。

合成会消耗 Breeze Blue 额度。朗读文本和表演指令会发送至 Breeze Blue，API Key 由插件后端提供给官方 API。

## 排查问题

- **合成失败**。在 AstrBot「数据与日志 → 日志」查看错误及可用的上游 HTTP 状态。LLM 工具的 `INFO` 日志也会记录音色 ID、请求模型、语速和音量。服务端选择模型时显示为 `auto`。日志会遮蔽 API Key。
- **试听正常，聊天收不到语音**。检查当前 AstrBot 消息适配器的发送日志。聊天语音由适配器交付，消息平台可能重新编码音频。
- **网页无法播放某种格式**。网页试听和历史播放取决于浏览器的格式支持。可以在「设置」里改用 `MP3` 后重新试听。

合成日志包含来源、分段、耗时和音频大小。将日志级别切换为 `DEBUG` 可查看合成排队和音频归档记录。

## 相关文档

- [AstrBot 插件安装与管理](https://docs.astrbot.app/use/plugin.html)
- [AstrBot 插件可视化视图](https://docs.astrbot.app/dev/star/guides/plugin-views/)
- [Breeze Blue 语音合成 API](https://docs.breezeblue.ai/api-reference/text-to-speech/convert-text-to-speech)
