"""Turn changed code into numbers with CodeBERT, used as published."""

from __future__ import annotations

import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer

MODEL_NAME = "microsoft/codebert-base"
# Hugging Face's own conversion of the original file to safetensors, a format that
# cannot run code when it is loaded. Pinned, so results do not change over time.
REVISION = "99d7ef814601faaf7bdc2f774ffa7dade4f4d828"
MAX_TOKENS = 256
VECTOR_SIZE = 768


class CodeBert:
    def __init__(self):
        self.tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME, revision=REVISION)
        self.model = AutoModel.from_pretrained(
            MODEL_NAME, revision=REVISION, use_safetensors=True
        ).eval()

    def _tokens(self, added: str, removed: str) -> list[int]:
        a, r = (
            self.tokenizer.encode(text, add_special_tokens=False, truncation=True,
                                  max_length=MAX_TOKENS)
            for text in (added, removed)
        )
        room = MAX_TOKENS - 4  # <s> added </s></s> removed </s>
        keep_added = max(room - len(r), room // 2)  # share the space fairly
        a = a[:keep_added]
        start, end = self.tokenizer.bos_token_id, self.tokenizer.eos_token_id
        return [start, *a, end, end, *r[: room - len(a)], end]

    @torch.inference_mode()
    def vectors(self, code: list[tuple[str, str]], batch_size: int = 16) -> np.ndarray:
        """Average CodeBERT's output over the tokens of each commit."""
        tokens = [self._tokens(added, removed) for added, removed in code]
        result = np.zeros((len(code), VECTOR_SIZE), dtype=np.float32)
        # Similar lengths go together, which wastes less time on padding.
        order = np.argsort([len(t) for t in tokens])
        for start in range(0, len(order), batch_size):
            rows = order[start : start + batch_size]
            batch = self.tokenizer.pad(
                {"input_ids": [tokens[i] for i in rows]}, return_tensors="pt"
            )
            output = self.model(**batch).last_hidden_state
            mask = batch["attention_mask"].unsqueeze(-1)
            result[rows] = ((output * mask).sum(1) / mask.sum(1)).numpy()
        return result
