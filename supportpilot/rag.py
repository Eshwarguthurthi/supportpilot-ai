"""Retrieval over the policy documents in policies/*.md.

Each "## " section is one chunk, ranked by TF-IDF cosine similarity. That is enough for
a few pages of policy and needs no embedding service. For a large knowledge base, keep
search() and replace the index behind it.
"""

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer

from .config import ROOT
from .refunds import POLICY, RefundPolicy, money

MIN_SCORE = 0.08


@dataclass(frozen=True)
class Chunk:
    source: str
    section: str
    text: str


def load_chunks(folder: Path, policy: RefundPolicy = POLICY) -> list[Chunk]:
    """Limits in the documents come from the rules, so the two cannot disagree."""
    values = asdict(policy)
    for key in ("max_refund", "max_daily_total"):
        values[key] = money(values[key])
    chunks = []
    for path in sorted(folder.glob("*.md")):
        text = re.sub(r"\{\{(\w+)\}\}", lambda m: str(values[m[1]]), path.read_text(encoding="utf-8"))
        for part in re.split(r"^## ", text, flags=re.MULTILINE)[1:]:
            title, _, body = part.partition("\n")
            chunks.append(Chunk(path.name, title.strip(), " ".join(body.split())))
    return chunks


def _words(text: str) -> list[str]:
    """Drop common words, then cut simple endings so "returns" matches "return"."""
    return [re.sub(r"(?<=\w{3})(ing|ed|s)$", "", w)
            for w in re.findall(r"\w\w+", text) if w not in ENGLISH_STOP_WORDS]


class PolicyIndex:
    def __init__(self, folder: Path = ROOT / "policies"):
        self.chunks = load_chunks(folder)
        self._vectorizer = TfidfVectorizer(
            tokenizer=_words, token_pattern=None, ngram_range=(1, 2), sublinear_tf=True)
        # The title is repeated because it says best what a section is about.
        self._matrix = self._vectorizer.fit_transform(
            f"{c.section} {c.section} {c.text}" for c in self.chunks)

    def search(self, query: str, k: int = 3) -> list[dict]:
        scores = (self._matrix @ self._vectorizer.transform([query]).T).toarray().ravel()
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        return [{**asdict(self.chunks[i]), "score": round(float(scores[i]), 3)}
                for i in best if scores[i] >= MIN_SCORE]
