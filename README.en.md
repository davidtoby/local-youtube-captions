# Local YouTube Captions

[简体中文](README.md) · English

Generate **English–Chinese AI captions** for YouTube on an Apple Silicon Mac. The extension checks for existing YouTube captions, transcribes the audio when needed, and displays both languages in sync with the player. The finished bilingual `.en-zh.srt` is saved to `~/Downloads` by default.

Use it when a video has no captions or when the available track lacks the language you need. The project brings the core workflow of Immersive Translate’s **YouTube AI subtitles** to the Mac, including audio-to-subtitle generation, translation, timed playback, and export. You control which models process the video and keep a reusable subtitle file on disk. [Immersive Translate’s description of YouTube AI subtitle generation](https://immersivetranslate.com/en/video/auto-translate-subtitles/)

## What you can do

- **Transcribe on the Mac.** Choose Whisper Large v3, Whisper Large v3 Turbo, or Qwen3-ASR 0.6B or 1.7B. The Qwen options use 8-bit MLX weights and a separate forced aligner for word-level timing.
- **Correct and translate with context.** The extension detects English or Chinese speech and generates the other language. Use on-device Gemma 4 E4B or a configured provider such as DeepSeek. You can save your preferred model combination.
- **Get one bilingual SRT.** Both lines in each cue share the source audio’s start and end times. The captions work in the browser overlay and in players that support SRT.
- **Track a job and come back to it.** The panel shows progress and estimated time remaining. A completed result shows the actual elapsed time, a breakdown that adds up to the total, and the device and models used. Reopening the video displays the saved measurements. [See the workflow and timing breakdown](#job-workflow-and-timing-breakdown)
- **Work across Macs.** Choose the current Mac or Mac Studio for transcription, then choose a Studio model, a local model, or a configured API provider for correction and translation.
- **Reuse existing captions.** Align the English and Chinese tracks, then translate the missing language for each one-sided cue. Keep existing text and timecodes. Use speech recognition when no usable track is available.
- **Process videos in parallel.** Start a task from each YouTube tab. Each tab shows its own progress and result, with automatic queueing when resources are busy.

## Screenshots

These screenshots show the v0.3.0 panel and caption overlay using demo data. The extension panel currently uses Simplified Chinese.

<img src="docs/images/generation-panel.png" width="380" alt="Extension panel showing Qwen3-ASR and Gemma, progress, an estimated time remaining, model settings, and automatic saving">

![English and Chinese captions aligned to the player at 0:06](docs/images/bilingual-playback.png)

## Install

You’ll need an Apple Silicon Mac, Homebrew, and Chrome 116 or later. Initial setup downloads model weights and requires network access and disk space.

```bash
git clone https://github.com/davidtoby/local-youtube-captions.git
cd local-youtube-captions
brew install uv ffmpeg whisper-cpp openai-whisper yt-dlp
./setup.command full
./start.command
```

1. Open `chrome://extensions` in Chrome and turn on **Developer mode**.
2. Select **Load unpacked** and choose the repository’s `extension/` directory. You can pin the extension to the toolbar.
3. Open a regular YouTube watch page, click the extension, then select **生成双语字幕** (Generate bilingual subtitles). Keep the local service running.

`full` installs the default **Whisper Large v3 + Gemma 4 E4B** setup. To add Turbo and both Qwen models, run `./setup.command turbo qwen`. Setup reuses downloaded weights. To update an existing installation, restart `start.command`, reload the extension in Chrome, and refresh the YouTube page.

Generation settings show the installed `yt-dlp` version on the selected device and flag newer stable releases. The caption service reads the installed version and caches stable release information from GitHub. Package updates are manual.

On HTTP 403, the service checks which of the available YouTube audio formats can be downloaded and retries once. If the retry fails, check the version shown in the panel. Update on the Mac running the job with `HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_AUTOREMOVE=1 brew upgrade yt-dlp`. For a local audio or video file, use the `--file` command-line option below.

## Job workflow and timing breakdown

1. When you open a video, the extension looks up its ID in the local bilingual cache. A cache hit shows the subtitles and the timing saved with that result.
2. When you request new subtitles, the job runs on your Mac or Mac Studio. The job queues on the corresponding device if a process slot or model memory is unavailable.
3. The service checks YouTube for existing captions. It keeps complete English and Chinese cues and fills any one-sided cues at their original timestamps. If there are no usable captions, it downloads the audio, converts it to WAV, transcribes and aligns it, then corrects and translates the result.
4. When using Mac Studio, Studio can return completed bilingual captions or a timestamped source transcript for translation on your Mac or through the selected API. The controlling Mac verifies the returned file, writes the playback cache, and exports it to Downloads when enabled.

**Actual elapsed time** starts when the controlling Mac's service receives a new job and ends when the subtitle cache file and any enabled download copy have been written. The remaining-time estimate updates during processing. The completed panel shows measured durations under **耗时明细** (Timing breakdown).

| Panel entry | What it measures |
| --- | --- |
| Local queue, Mac Studio queue | Waiting for a process slot or model memory on the corresponding device. |
| Waiting for a Studio job | Time this request spent waiting after attaching to a job already running on Studio. |
| Check and read existing captions | Looking up YouTube caption tracks and reading usable captions and timestamps. |
| Audio download, audio preparation | Fetching the audio, detecting its format, and converting it to WAV. |
| Transcription and word alignment | Starting the recognition model, recognizing speech, and aligning timestamps. |
| Correction and translation | Loading the local editor, or waiting for the chosen API reply, and correcting and translating captions. |
| Studio return and verification | Fetching the source or completed subtitles, verifying their checksum, and writing a local temporary copy. |
| SRT, cache, and export | Writing and validating the SRT, saving the playback cache, and exporting to Downloads when enabled. |
| Scheduling, connection, and polling overhead | Time outside the individually measured stages, such as dispatch, SSH submission, polling, and subprocess startup. |

The durations are displayed to the millisecond and add up to the actual total. Model stages skipped when using existing captions are marked as skipped. Reusing a cached Studio transcript contributes no historical recognition time to the new job. Older jobs with a known total and partial measurements show the difference as unrecorded by stage. [Caption storage, temporary audio, and exports](docs/storage.en.md)

## Data and settings

The popup header shows the extension version Chrome has loaded.

The main subtitle cache is under the project's `.local/caption-cache/`, and exported SRT copies default to `~/Downloads/` on the Mac running Chrome. The Mac that transcribes audio uses the system temporary directory and cleans it on completion or ordinary failure. [See the storage locations, data flow, and cleanup behavior on both Macs](docs/storage.en.md)

- With Gemma selected, recognition, correction, and translation all run on the Mac. The app fetches the audio track through `yt-dlp`. Its service listens on `127.0.0.1:8769`.
- API providers are optional. Add compatible endpoints in a [local TOML configuration](README.md#api-模型配置) at `~/.key/LLM-API-Key.token`. When you select a provider, the panel shows where subtitle text and neighboring context are sent. Audio recognition runs on the Mac. The on-device option requires no API key.
- The app automatically loads results cached by video ID in `.local/caption-cache/` and saves an export to `~/Downloads` by default. Deleting the exported copy leaves the cache available for playback and another export. To compare model combinations, select new models and choose **用所选模型重新生成** (Regenerate with selected models).

Drag a visible caption inside the player to reposition it. In **字幕外观** (Caption appearance), choose bilingual, Chinese-only, or English-only display and adjust each mode's font size and text color. Saving the current mode as a default also saves its position for later videos. Restoring saved defaults discards temporary changes on the current video.

## Autostart and Mac Studio

After installing the models, run `./install-autostart.command` from the project directory on each Mac that runs the service. It installs startup and recovery entries for the current user and writes to `.local/autostart.log`. A FileVault-protected Mac needs its startup disk unlocked first.

For subtitle timing issues, check `.local/autostart.log` on the Mac that ran the job. Search for `srt_invalid_timing` for validation failures, `qwen_srt_timing_repair` for bounded extensions of zero-duration cues, or `qwen_srt_timing_merge` for merges with the next cue at the same start time. These events include the stage, cue number, timecodes, and audio duration.

For Mac Studio Qwen4 translation failures, the panel distinguishes SSH session failures, an unreachable remote caption service, and Ollama request timeouts. Each Ollama translation batch can generate up to 2,048 tokens. If the model reports truncation, the service retries with smaller batches. With autostart enabled, search for `translation_output_limit` in `.local/autostart.log` on the Mac that sent the translation request to see the affected cue numbers and whether the batch was split.

When generation fails, the panel shows the device and models used for that attempt. Changes to the drop-down selections apply to the next submission. Translation API errors distinguish request timeouts, interrupted connections, HTTP status codes, and invalid response formats.

To run models on a second Mac, install the same service there, run `./setup.command full turbo qwen`, and verify noninteractive SSH access. On the Mac that controls the extension, create `.local/caption-executor.json`, then restart the local service and reload the extension.

```json
{"destination": "your-user@studio-host", "label": "Mac Studio"}
```

Choose the execution device under **生成设置** (Generation settings). Mac Studio checks existing captions and runs the selected transcription model when needed. Choose Studio Gemma 4 E4B, Studio Gemma 4 26B-A4B if installed, the controlling Mac's Gemma, or a provider configured on the controlling Mac for correction and translation. To add the 26B model, run `./setup.command gemma-26b` on the Studio.

A keyless Ollama HTTPS provider using `/api/chat` is routed over SSH to Studio's loopback Ollama service when its URL host matches the configured Studio SSH host. Other HTTPS providers keep certificate verification.

With a Studio editor, the finished captions return over SSH. With a local or API editor, the Studio returns a timestamped source or a ready-to-use bilingual track. API credentials are read on the Mac where they were configured. The controlling Mac verifies the returned file and handles playback, caching, and export. Each service listens on its own loopback address.

Concurrent jobs are limited by the Mac executing them. The default is two jobs from 24 GiB to under 60 GiB, three jobs at 60 GiB or more, and one job on smaller Macs. To change the ceiling, create `.local/caption-capacity.json` in that Mac's project, set a value from 1 to 8, and restart the service. Model memory limits continue to apply.

```json
{"maxJobs": 3}
```

Set the actual SSH account and host name on your own Mac. Verify the SSH host key through a trusted channel before the first connection. Runtime configuration, credentials, and caption caches stay on their respective Macs.

## Translation API configuration

In `~/.key/LLM-API-Key.token`, give each model its own `[providers.<id>]` table with `display_name`, `api_type`, `model`, the full request URL, and the provider's `api_key` if required. Use letters, digits, hyphens, and underscores in the table ID. Copy the provider's full model ID into `model`, including any periods.

| Protocol | `api_type` | Full request URL field |
| --- | --- | --- |
| OpenAI Chat Completions | `openai_chat_completions` | `chat_completions_url` |
| OpenAI Responses | `openai_responses` | `responses_url` |
| Anthropic Messages | `anthropic_messages` | `messages_url` |
| Ollama Chat | `ollama_chat` | `chat_url` |

Gateway credentials also need permission for the requested model and client. If the model appears in the gateway's list, verify inference with a short text request.

## Command line and benchmark

To process a local video and write a single bilingual SRT into a new directory:

```bash
./batch-srt.command --file "/path/to/video.mp4" \
  --asr qwen-1.7b --output-dir "$PWD/subtitle-output"
```

Use `--url` for a single YouTube video link. Use `--language en` or `--language zh` to set the source language explicitly. On an M3 Pro, a combined 88.5-second synthetic English and Mandarin test took 11.86 seconds with Qwen3-ASR 0.6B, 12.61 seconds with 1.7B, 36.56 seconds with Whisper Large v3 Turbo, and 62.50 seconds with Large v3. Timing includes model loading and alignment. [Benchmark method, error rates, and memory measurements in Chinese](BENCHMARK.md)

## Scope

The extension supports regular YouTube watch pages and English or Chinese speech. Existing captions can include uploaded tracks and YouTube's original-language automatic captions. English videos also have an optional live mode using `whisper.cpp base.en` and Argos. Caption quality depends on the original captions or audio and the selected models.

Stars, forks, and feedback through GitHub Issues are welcome.
