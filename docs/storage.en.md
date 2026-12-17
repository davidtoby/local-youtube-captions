# Caption storage, temporary audio, and exports

[简体中文](storage.md) · English

Paths relative to the project refer to its checkout on the Mac running the service. When you use Mac Studio, each Mac has its own checkout and caches.

| Data | Location | Retention |
| --- | --- | --- |
| Main bilingual cache | `.local/caption-cache/<video ID>/` | Retained. Contains a bilingual SRT and `captions.json` with playback cues, models, and recorded timing. |
| Source transcript cache | `.local/transcript-cache/<video ID>/` on the Mac that performed transcription | Retained. Split workflows can reuse timestamped source captions and their language and duration metadata. |
| Exported bilingual SRT copy | `~/Downloads/` on the Mac running Chrome | Written when automatic saving is enabled or when you choose **Save to Downloads**. The filename includes the title and video ID and ends in `.en-zh.srt`. |
| Temporary full-track audio | `local-batch-captions-*` under the system temporary directory on the Mac performing transcription | The downloaded track and normalized WAV are removed after transcription or an ordinary failure. |
| Temporary live audio | `local-captions-*` under the system temporary directory on the Mac performing recognition | The WAV and intermediate results are removed after processing each chunk. |
| Autostart service log | `.local/autostart.log` on the Mac running the service | Available for troubleshooting. Logs can contain video IDs, models, and file paths. Review them before sharing. |

## How captions move

1. The extension checks the local bilingual cache first. A cache hit loads subtitles by video ID and can be exported again.
2. A new job first checks for existing YouTube captions and fills any missing English or Chinese lines cue by cue. It downloads audio when no usable captions are available.
3. With Mac Studio selected, Studio checks the caption source and transcribes the audio if needed. It can return timestamped captions for translation on the controlling Mac or return completed bilingual captions. The Mac running Chrome saves the playback cache and exports a complete bilingual SRT to `~/Downloads/` by default.

Captions cached before the upgrade with missing English or Chinese lines need to be regenerated. Open the video and click **生成双语字幕** (Generate bilingual captions) to fill the gaps and export the new SRT.

Deleting an export in `~/Downloads/` leaves the playback cache available. To clear the subtitles for a video, remove that video's cache directory on the relevant Mac. Direct command-line use of `batch-srt.command` writes the finished subtitles to its `--output-dir`.

The system temporary directory depends on the launch environment. Common locations are `/tmp` and the macOS user temporary directory. The extension currently has no scheduled sweep for old audio. A forced process termination or power loss may leave a temporary directory behind. The application cleans up its temporary copies of user-supplied media and leaves the supplied files in place.

## How elapsed time is measured

Elapsed time starts when the service receives a new job and ends when the subtitle cache file and any enabled export have been written. It includes waiting. The popup shows the applicable stages to millisecond precision so the displayed values add up to the total.

| Stage | What it includes |
| --- | --- |
| Local queue, Studio queue | Waiting for a process slot or model memory on the corresponding Mac. |
| Waiting for a Studio job | Time spent waiting when the local request attaches to a job already running on Studio. |
| Check and read existing captions | Fetching the YouTube track list, reading captions, and building their time axis. |
| Audio download, audio preparation | Fetching the audio, detecting its format, and converting it to a WAV for recognition. |
| Transcription and word alignment | Starting the recognition model, converting speech to text, and aligning timestamps. |
| Correction and translation | Loading the local editor or waiting for the chosen API, then correcting and translating captions. |
| Studio return and verification | Fetching the SRT or source transcript, checking its checksum, and writing a local temporary copy. |
| SRT, cache, and export | Writing and validating subtitles, saving the playback cache, and exporting to Downloads when enabled. |
| Scheduling, connection, and polling overhead | Elapsed time outside the separately measured stages, including dispatch, SSH submission, status polling, and subprocess startup. |

The panel labels skipped stages. A previously cached Studio transcript contributes no historical transcription time to a new translation job. Reopening a video shows its saved timing. When reusing a finished Studio result, the app retains the original timing where available. For older jobs with partial measurements, the difference is labeled as unrecorded by stage.
