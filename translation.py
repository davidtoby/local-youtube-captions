"""Local English-to-Chinese translation shared by both caption workflows."""

import ctranslate2
import sentencepiece


class EnglishToChinese:
    def __init__(self, model_path):
        self.tokenizer = sentencepiece.SentencePieceProcessor(
            model_file=str(model_path / "sentencepiece.model")
        )
        self.translator = ctranslate2.Translator(
            str(model_path / "model"), device="cpu", compute_type="float32", intra_threads=4
        )

    def translate(self, texts):
        inputs = self.tokenizer.encode(texts, out_type=str)
        results = self.translator.translate_batch(inputs, beam_size=3, max_batch_size=32)
        return [self.tokenizer.decode(result.hypotheses[0]).replace("▁", " ").strip()
                for result in results]
