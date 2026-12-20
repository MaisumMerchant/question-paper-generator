"""Two-stage duplicate detection.

Stage 1 (hashes):
    exact     normalized text identical          -> not stored; years merged

Stage 2 (similarity score, 0..1; thresholds in `Thresholds`):
    >= near_exact   effectively the same text (OCR noise, a typo) -> not stored; years merged
    template        same once numbers are masked (score on masked
                    text >= template)                              -> stored, same cluster
    >= loose        a variant of the same question                -> stored, same cluster
    <  loose        distinct                                       -> stored, own cluster

Similarity is a TF-IDF cosine over character n-grams, with document
frequencies taken from the pool being compared (same class, subject, language
and question type). IDF matters: exam questions share a lot of boilerplate
("with the help of a neat labelled diagram"), and without it two different
questions in the same sentence frame score ~0.9. N-grams need no model and
work the same for English, Urdu and Sindhi. A multilingual sentence-embedding
backend (pgvector) can be added later behind the same rules.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from .normalize import NUM_TOKEN, mask_numbers, normalize, sha


@dataclass(frozen=True)
class Thresholds:
    near_exact: float = 0.97
    template: float = 0.95
    loose: float = 0.85


DEFAULT_THRESHOLDS = Thresholds()
IDF_FULL_POOL = 30


def ngrams(text: str, n: int = 3) -> Counter[str]:
    """Character n-gram counts, each word padded with spaces."""
    grams: Counter[str] = Counter()
    for word in text.split():
        w = f" {word} "
        if len(w) <= n:
            grams[w] += 1
            continue
        for i in range(len(w) - n + 1):
            grams[w[i : i + n]] += 1
    return grams


@dataclass
class Fingerprint:
    normalized: str
    template: str
    exact_hash: str
    template_hash: str
    grams: Counter[str] = field(repr=False, default_factory=Counter)
    tgrams: Counter[str] = field(repr=False, default_factory=Counter)

    @classmethod
    def of(cls, text: str, language: str) -> "Fingerprint":
        n = normalize(text, language)
        t = mask_numbers(n)
        return cls(n, t, sha(n), sha(t), ngrams(n), ngrams(t))

    @property
    def has_numbers(self) -> bool:
        return NUM_TOKEN in self.template


class Corpus:
    """Document frequencies of n-grams across one pool of questions."""

    def __init__(self) -> None:
        self.n = 0
        self.df: Counter[str] = Counter()
        self.tdf: Counter[str] = Counter()

    def add(self, fp: Fingerprint) -> None:
        self.n += 1
        self.df.update(fp.grams.keys())
        self.tdf.update(fp.tgrams.keys())

    def cosine(self, a: Counter[str], b: Counter[str], template: bool = False) -> float:
        """TF-IDF cosine of new document `a` against pool member `b`.

        `a` is not in the pool yet, so it is counted in on the fly; otherwise
        in a tiny pool every n-gram of `a` would look rare and scores would drop.
        """
        df = self.tdf if template else self.df
        n = self.n + 1
        # Document frequencies mean little in a small pool, so IDF fades in
        # and reaches full strength at IDF_FULL_POOL questions.
        w = min(1.0, n / IDF_FULL_POOL)
        idf = {g: 1.0 + w * math.log((n + 1) / (df.get(g, 0) + (g in a) + 1)) for g in a.keys() | b.keys()}
        dot = sum(v * b[g] * idf[g] ** 2 for g, v in a.items() if g in b)
        if not dot:
            return 0.0
        na = math.sqrt(sum((v * idf[g]) ** 2 for g, v in a.items()))
        nb = math.sqrt(sum((v * idf[g]) ** 2 for g, v in b.items()))
        return dot / (na * nb)


@dataclass
class Candidate:
    """An existing question that a new one is compared against."""

    id: str
    cluster_id: str
    fingerprint: Fingerprint


@dataclass
class Match:
    kind: str  # "exact" | "near_exact" | "template" | "loose" | "distinct"
    score: float
    candidate: Candidate | None = None

    @property
    def stores_new_row(self) -> bool:
        return self.kind in ("template", "loose", "distinct")


_RANK = {"template": 2, "loose": 1, "distinct": 0}


class Deduplicator:
    def __init__(self, thresholds: Thresholds = DEFAULT_THRESHOLDS):
        self.t = thresholds

    def classify(self, fp: Fingerprint, candidates: Iterable[Candidate], corpus: Corpus | None = None) -> Match:
        candidates = list(candidates)
        for c in candidates:
            if c.fingerprint.exact_hash == fp.exact_hash:
                return Match("exact", 1.0, c)

        if corpus is None:
            corpus = Corpus()
            for c in candidates:
                corpus.add(c.fingerprint)

        best = Match("distinct", 0.0)
        for c in candidates:
            cfp = c.fingerprint
            score = corpus.cosine(fp.grams, cfp.grams)
            if score >= self.t.near_exact:
                return Match("near_exact", score, c)
            kind = "distinct"
            if fp.has_numbers and cfp.has_numbers and (
                cfp.template_hash == fp.template_hash
                or corpus.cosine(fp.tgrams, cfp.tgrams, template=True) >= self.t.template
            ):
                kind = "template"
            elif score >= self.t.loose:
                kind = "loose"
            if kind != "distinct" and (_RANK[kind], score) > (_RANK[best.kind], best.score):
                best = Match(kind, score, c)
            elif best.kind == "distinct" and score > best.score:
                best = Match("distinct", score)
        return best
