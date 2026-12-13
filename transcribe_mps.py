"""Run the installed OpenAI Whisper Large v3 with word timestamps on Apple Silicon."""

import sys
from pathlib import Path

import torch
import whisper
from whisper import timing
from whisper.utils import get_writer


def main():
    checkpoint, audio, output = map(Path, sys.argv[1:4])
    language, model_name = sys.argv[4:]
    if not torch.backends.mps.is_available():
        raise RuntimeError("本机 Whisper 的 PyTorch 环境未启用 MPS。")

    # Upstream CPU DTW casts to float64 before moving tensors off the device.
    # Move the alignment matrix first because MPS lacks float64.
    upstream_dtw = timing.dtw

    def dtw_with_mps(matrix):
        return upstream_dtw(matrix.cpu() if matrix.device.type == "mps" else matrix)

    timing.dtw = dtw_with_mps
    model = whisper.load_model(str(checkpoint), device="mps")
    # A file path loads local weights without fetching anything. Restore the
    # same word-alignment heads Whisper selects for the named Large v3 model.
    model.set_alignment_heads(whisper._ALIGNMENT_HEADS[model_name])
    result = model.transcribe(
        str(audio),
        task="transcribe",
        language=None if language == "auto" else language,
        fp16=False,
        word_timestamps=True,
        condition_on_previous_text=True,
        verbose=False,
    )
    get_writer("srt", str(output))(result, "normalized.wav", {
        "max_line_width": 44,
        "highlight_words": False,
    })
    (output / "language.txt").write_text(result["language"], encoding="utf-8")


if __name__ == "__main__":
    main()
