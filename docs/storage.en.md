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
2. A new job first checks for existing YouTube captions. It combines usable English and Chinese tracks, or translates the missing language when only one track is available. It downloads audio when no usable captions are available.
3. With Mac Studio selected, Studio downloads and transcribes the track. It can return a timestamped source transcript for translation on the controlling Mac or return completed bilingual captions. The Mac running Chrome saves the bilingual playback cache and optional exported copy.

Deleting an export in `~/Downloads/` leaves the playback cache available. To clear the subtitles for a video, remove that video's cache directory on the relevant Mac. Direct command-line use of `batch-srt.command` writes the finished subtitles to its `--output-dir`.

The system temporary directory depends on the launch environment. Common locations are `/tmp` and the macOS user temporary directory. The extension currently has no scheduled sweep for old audio. A forced process termination or power loss may leave a temporary directory behind. The application cleans up its temporary copies of user-supplied media and leaves the supplied files in place.
