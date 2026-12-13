"""Transcribe a local WAV with Qwen3-ASR and its MLX forced aligner."""

import sys
from pathlib import Path

from mlx_qwen3_asr import transcribe
from mlx_qwen3_asr.writers import write_srt


def main():
    model, aligner, audio, directory, language = sys.argv[1:]
    output = Path(directory)

    def progress(event):
        if event.get("event") == "chunk_completed" and isinstance(event.get("progress"), (float, int)):
            print(f"local-captions-progress:{event['progress']:.4f}", flush=True)

    result = transcribe(
        audio, model=model, forced_aligner=aligner, return_timestamps=True,
        language={"auto": None, "en": "English", "zh": "Chinese"}[language],
        on_progress=progress,
    )
    if result.truncated:
        raise ValueError("Qwen3-ASR 的转写遇到输出长度限制。")
    write_srt(result, str(output / "normalized.srt"))
    code = {"english": "en", "chinese": "zh", "mandarin": "zh", "cantonese": "yue"}.get(
        result.language.casefold(), result.language
    )
    (output / "language.txt").write_text(code, encoding="utf-8")


if __name__ == "__main__":
    main()
