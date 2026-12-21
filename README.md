# Local YouTube Captions · 本地 AI 字幕

简体中文 · [English](README.en.md)

在 Apple Silicon Mac 上，为 YouTube 视频生成**中英双语字幕**。插件先检查 YouTube 已有字幕，必要时再获取音轨并转写。字幕按视频时间显示，生成后默认将一份 `.en-zh.srt` 保存到 macOS 的 `~/Downloads`。

如果视频没有 CC，或者已有的字幕缺少你需要的语种，可以用视频原声生成字幕。这个项目把沉浸式翻译 **YouTube AI 字幕**的核心流程带到本机，包括从音频生成字幕、翻译、播放器内同步显示和导出。你可以自己选择转写和翻译模型，每次生成的字幕文件也都能本地留存。 [沉浸式翻译的 YouTube AI 字幕说明](https://immersivetranslate.com/en/video/auto-translate-subtitles/)

## 功能

- **本地语音转写**。支持 Whisper Large v3、Whisper Large v3 Turbo、Qwen3-ASR 0.6B 和 1.7B。Qwen 使用 MLX 8-bit 权重和单独的 ForcedAligner 做词级对齐。
- **结合上下文校准和翻译**。自动识别英文或中文原声。可以用本机 Gemma 4 E4B 校准错字并翻译成另一种语言，也可以选择配置好的 DeepSeek 或兼容的 API 模型。面板可以保存默认组合。
- **一份双语 SRT**。每条字幕把英文和中文放在同一组起止时间下，校准和翻译沿用原声的时间码。浏览器同步显示，文件也可以在支持 SRT 的播放器中使用。
- **可关闭的生成面板**。可以查看模型、处理阶段、完成百分比和预计剩余时间。完成后显示实际总耗时、可相加的分项明细，以及该次任务使用的设备和模型。重新打开视频会读取原来的计时。 [查看任务流程与耗时明细](#任务流程与耗时明细)
- **跨 Mac 运行**。可以从 Chrome 选择本机或 Mac Studio 转写，在 Studio、本机或已配置的提供商中选择校准与翻译模型。
- **优先使用已有字幕**。对齐中英两轨并逐条检查，缺英文就补译英文，缺中文就补译中文。保留已有字幕的文字和时间码。缺少可用字幕时走音轨转写。
- **并行处理视频**。在多个 YouTube 标签页分别发起任务，各自查看进度和结果。计算资源不足时任务会自动排队。

## 界面示例

以下截图使用演示数据，展示实际插件界面及播放器叠加字幕。

<img src="docs/images/generation-panel.png" width="380" alt="控制面板显示 Qwen3-ASR 和 Gemma、校准翻译进度、预计剩余时间、模型选择和自动保存设置">

![在播放器时间轴 0:06 显示同步的中英双语字幕](docs/images/bilingual-playback.png)

## 安装

需要 Apple Silicon Mac、Homebrew 和 Chrome 116 或更新版本。首次安装需要网络和磁盘空间来下载模型。

```bash
git clone https://github.com/davidtoby/local-youtube-captions.git
cd local-youtube-captions
brew install uv ffmpeg whisper-cpp openai-whisper yt-dlp
./setup.command full
./start.command
```

1. 在 Chrome 打开 `chrome://extensions` 并打开「开发者模式」。
2. 点「加载已解压的扩展程序」，选择这个仓库里的 `extension/` 文件夹，然后可以把扩展固定到工具栏。
3. 打开常规 YouTube 视频观看页，点插件图标，再点「生成双语字幕」。使用时保持本地服务在运行。

`full` 安装默认组合 **Whisper Large v3 + Gemma 4 E4B**。如需额外安装 Turbo 和两款 Qwen 模型，运行 `./setup.command turbo qwen`。已有的模型会复用。更新已安装版本时，重启 `start.command`，在 Chrome 扩展页点「重新加载」，再刷新视频页。

生成设置会显示所选设备安装的 `yt-dlp` 版本，并提示是否有较新的稳定版。安装版本通过字幕服务读取，稳定版信息取自 GitHub 并缓存。更新不会自动安装。

音轨下载遇到 HTTP 403 时，服务会重新检查 YouTube 提供的候选音轨，并重试一次。如果仍然失败，可检查面板版本提示，在执行任务的那台 Mac 上运行 `HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_AUTOREMOVE=1 brew upgrade yt-dlp`。使用已有的本地音视频时，可使用下文的 `--file` 命令行方式。

## 任务流程与耗时明细

1. 打开视频时，插件先按视频 ID 查询本机的双语字幕缓存。命中时直接显示字幕和原任务保存的耗时。
2. 点「生成双语字幕」后，任务进入本机或 Mac Studio。所需的并行槽位或模型内存不足时，会在对应设备排队。
3. 服务先检查 YouTube 已有字幕。已有两种语言的条目直接使用，单语条目按原时间码补齐另一种语言。没有可用字幕时，才下载音轨、转成 WAV、转写和对齐，再校准并翻译。
4. 使用 Mac Studio 时，Studio 可以直接生成双语字幕，也可以把带时间码的原声字幕回传给本机，再由本机或指定的 API 翻译。本机校验回传文件，写入播放缓存，并按设置导出到 Downloads。

**实际总耗时**从本机字幕服务接收新任务开始，到字幕缓存文件和启用的下载副本写入为止。处理中的「预计剩余」会随进度变化，完成页的「耗时明细」显示这次运行的实测时间。

| 面板分项 | 包含的时间 |
| --- | --- |
| 本机排队、Mac Studio 排队 | 等待相应设备的并行槽位或可用模型内存。 |
| 等待 Studio 任务 | 接续已经在 Studio 运行的任务时，本次请求实际等候的时间。 |
| 检查与读取已有字幕 | 查询 YouTube 字幕轨道，读取可用字幕与时间码。 |
| 获取音轨、音频预处理 | 下载音轨、检测格式并转换成用于转写的 WAV。 |
| 转写与词级对齐 | 启动转写模型、识别语音和对齐字幕时间码。 |
| 校准与翻译 | 加载本地校准翻译模型，或等待所选 API 的回复，以及执行校准和翻译。 |
| Studio 回传与校验 | 取回原声或成品字幕、验证校验和并写入本机临时文件。 |
| 生成 SRT、缓存与导出 | 写出并验证 SRT、保存播放缓存，以及启用时写入 Downloads。 |
| 调度、连接与轮询等开销 | 未单独计量的剩余时间，例如派发任务、提交 SSH 请求、轮询状态和启动子进程。 |

各分项以毫秒显示，相加等于实际总耗时。已有字幕跳过的模型阶段会标为「已跳过」，复用 Studio 原声缓存时不会把旧的转写时间计入本次。旧任务如缺少阶段记录，已知总耗时中的差额会显示为「未分项记录」。 [字幕、音频与导出文件](docs/storage.md)

## 数据和设置

点击扩展图标后，弹窗标题旁会显示 Chrome 当前加载的版本。

字幕主缓存放在项目的 `.local/caption-cache/`，导出的 SRT 副本默认写到 Chrome 所在 Mac 的 `~/Downloads/`。执行转写的 Mac 使用系统临时目录存放音轨，正常结束或普通报错时会清理。 [查看本机与 Mac Studio 的存储位置、清理时机和数据流](docs/storage.md)

- 选择本机 Gemma 时，转写、校准和翻译均在 Mac 上执行。音轨通过 `yt-dlp` 获取，服务仅监听本机的 `127.0.0.1:8769`。
- 配置外部校准翻译模型是可选的。插件从 `~/.key/LLM-API-Key.token` 读取 [TOML 配置](#api-模型配置)。选用 API 模型时，字幕文本和相邻文本会发送给面板标出的服务，音频在本机转写。使用本地模型无需配置密钥。
- 项目把缓存保存在 `.local/caption-cache/`，按视频 ID 自动读取。默认导出位置是 `~/Downloads`。删除下载副本后，视频仍从本机缓存加载字幕，也可以在面板再次保存。需要对比模型时，可以选另一组模型，再点「用所选模型重新生成」。

在播放器上抓住已显示的字幕即可上下或左右拖动。面板的「字幕外观」可切换中英双语、纯中文和纯英文。每种模式的字号和颜色可以分别调整。「将当前模式设为默认」会保存该模式的外观及当前位置，之后打开视频时自动使用。「恢复已保存默认」会撤回当前视频上的临时调整。

## 自启动与 Mac Studio

在每台运行服务的 Mac 上，先完成模型安装，再在项目目录运行 `./install-autostart.command`。它安装当前用户的开机启动和恢复规则，日志在 `.local/autostart.log`。启用了 FileVault 的 Mac 需要先解锁启动磁盘。

遇到字幕时间轴问题时，在实际计算的机器上查看 `.local/autostart.log`。搜索 `srt_invalid_timing` 可定位校验失败，`qwen_srt_timing_repair` 记录零时长补时，`qwen_srt_timing_merge` 记录与下一条共用起点时的合并。日志会记录阶段、条目编号、时间码和音轨时长。

遇到 Mac Studio Qwen4 翻译问题时，面板会区分 SSH 会话异常、远端字幕服务不可达和 Ollama 请求超时。每批 Ollama 翻译最多生成 2,048 个 token，模型报告截断时会缩小批次重试。启用自启动的情况下，在发起翻译请求的 Mac 的 `.local/autostart.log` 搜索 `translation_output_limit`，可以看到受影响的字幕编号和是否拆批。

生成失败时，面板显示该次任务实际使用的设备和模型。更改下拉框只影响下一次提交。翻译 API 错误会分别显示请求超时、连接中断、HTTP 状态码或回复格式异常。

若要从当前 Mac 使用另一台 Mac 的模型，请先在远端安装同一版本的服务，用 `./setup.command full turbo qwen` 准备模型，并验证自己的 SSH 配置可以非交互登录远端。在控制插件的 Mac 上创建 `.local/caption-executor.json`，重启本地服务并重新加载扩展。

```json
{"destination": "your-user@studio-host", "label": "Mac Studio"}
```

在「生成设置」的「计算设备」中选择本机或 Mac Studio。Studio 检查已有字幕，必要时获取音轨并转写。校准与翻译可以选 Studio 的 Gemma 4 E4B、已安装的 Gemma 4 26B-A4B、本机 Gemma，或本机配置的 API 模型。要安装 26B，在 Studio 运行 `./setup.command gemma-26b`。

选择 Studio 模型时，字幕在 Studio 上处理后回传。选择本机或 API 模型时，Studio 回传带时间码的原声字幕或可直接使用的双语字幕，由控制插件的 Mac 继续处理。模型 API 密钥由配置它的 Mac 读取。结果通过 SSH 回传并校验，由控制插件的 Mac 负责播放器叠加、缓存和下载。两台服务都只监听各自的回环地址。

并行上限由执行任务的 Mac 决定。默认 24 GiB 到不足 60 GiB 的设备并行 2 路，60 GiB 及以上并行 3 路，内存较小的设备并行 1 路。可以在该机器的项目目录内创建 `.local/caption-capacity.json`，将并行上限设为 1 到 8 路，重启服务后生效。内存限制会根据所选模型保留必要的空间。

```json
{"maxJobs": 3}
```

请在本机配置实际的 SSH 账号和主机名。首次连接时通过可信渠道核对 SSH 主机密钥。运行配置、连接凭据和字幕缓存保存在各自的 Mac 上。

## API 模型配置

<details>
<summary>查看可选 TOML 配置示例</summary>

在自己的 Mac 上创建 `~/.key/LLM-API-Key.token`，填入服务商给出的实际模型 ID 和密钥。建议用 `chmod 600 ~/.key/LLM-API-Key.token` 限制文件读取权限。

```toml
[providers.deepseek]
display_name = "DeepSeek"
api_type = "openai_chat_completions"
api_key = "REPLACE_WITH_YOUR_KEY"
chat_completions_url = "https://api.deepseek.com/chat/completions"
model = "REPLACE_WITH_PROVIDER_MODEL_ID"
```

按供应商和令牌分组支持的协议填写 `api_type` 和对应的完整请求 URL。每个模型使用独立的 `[providers.<id>]` 表。表 ID 可以使用字母、数字、连字符和下划线。模型 ID 原样填写到 `model`，其中可以包含小数点。

| 接口协议 | `api_type` | 填写完整 URL 的字段 |
| --- | --- | --- |
| OpenAI Chat Completions | `openai_chat_completions` | `chat_completions_url` |
| OpenAI Responses | `openai_responses` | `responses_url` |
| Anthropic Messages | `anthropic_messages` | `messages_url` |
| Ollama Chat | `ollama_chat` | `chat_url` |

使用第三方中转服务时，令牌还需要允许所选模型和客户端。模型出现在清单中后，可用一条短文本推理请求验证实际调用权限。

如果一个无需 API 密钥的 Ollama HTTPS 配置使用 `/api/chat`，且 URL 主机名与已配置的 Studio SSH 主机相同，插件会通过 SSH 访问 Studio 的回环 Ollama 服务。其他 HTTPS 配置继续校验证书。

</details>

## 命令行和实测

命令行也支持本地文件。它会在指定的新目录中生成一份双语 SRT。

```bash
./batch-srt.command --file "/path/to/video.mp4" \
  --asr qwen-1.7b --output-dir "$PWD/subtitle-output"
```

把 `--file` 换成 `--url` 可处理单个 YouTube 视频链接。可用 `--language en` 或 `--language zh` 指定原声语种。在 M3 Pro 的一组 88.5 秒中英文合成样音上，Qwen3-ASR 0.6B 用时 11.86 秒，1.7B 用时 12.61 秒，Whisper Large v3 Turbo 用时 36.56 秒，Large v3 用时 62.50 秒。 [方法、错率和内存实测](BENCHMARK.md)

## 适用范围

插件支持常规 YouTube 观看页及中英文原声。已有字幕来源包括上传字幕和 YouTube 的原语种自动字幕。英文视频另有实时模式，使用 `whisper.cpp base.en` 和 Argos 分段生成字幕。字幕准确度取决于源字幕或音质，以及所选模型。

欢迎在 GitHub **Star**、**Fork**，或通过 Issues 分享使用反馈。
