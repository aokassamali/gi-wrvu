"""Character TF-IDF with independent binary logistic losses for done actions."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from giwrvu.extract.reader import Reading
from giwrvu.reports.benchmark import normalize

MAX_FEATURES = 8192
STRENGTHS = (1e-6, 1e-5, 1e-4)
THRESHOLDS = (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.60, 0.70)


def _grams(text, context):
    note = " ".join(text.casefold().split())
    if context:
        note = f"[{context}] {note}"
    note = f" {note} "
    return Counter(note[i : i + n] for n in (3, 4, 5) for i in range(len(note) - n + 1))


def _features(pairs):
    df = Counter()
    for pair in pairs:
        df.update(_grams(*pair).keys())
    vocabulary = dict(df.most_common(MAX_FEATURES))
    idf = 1 + np.log((1 + len(pairs)) / (1 + np.array(list(vocabulary.values()))))
    return {g: i for i, g in enumerate(vocabulary)}, idf.astype(np.float32)


def _matrix(pairs, vocab, idf):
    matrix = np.zeros((len(pairs), len(vocab)), dtype=np.float32)
    for row, pair in zip(matrix, pairs, strict=True):
        for gram, count in _grams(*pair).items():
            if gram in vocab:
                row[vocab[gram]] = count
        row *= idf
        norm = np.linalg.norm(row)
        if norm:
            row /= norm
    return matrix


def _sigmoid(logits):
    return 1 / (1 + np.exp(-np.clip(logits, -60, 60)))


def _logistic(x, y, strength, seed):
    """Adam on mean binary cross-entropy + L2. Each action is one independent column."""
    rng = np.random.default_rng(seed)
    weights = np.zeros((x.shape[1] + 1, y.shape[1]), dtype=np.float32)
    prior = (y.sum(axis=0) + 1) / (len(y) + 2)
    weights[-1] = np.log(prior / (1 - prior))
    first, second = np.zeros_like(weights), np.zeros_like(weights)
    grad = np.empty_like(weights)
    step = 0
    batch = 2048
    epochs = max(12, (80 + (len(x) - 1) // batch) // ((len(x) + batch - 1) // batch))
    for epoch in range(epochs):
        order = rng.permutation(len(x))
        for i in range(0, len(x), batch):
            ids = order[i : i + batch]
            rows = x[ids]
            diff = (_sigmoid(rows @ weights[:-1] + weights[-1]) - y[ids]) / len(ids)
            grad[:-1] = rows.T @ diff + strength * weights[:-1]
            grad[-1] = diff.sum(axis=0)
            step += 1
            first *= 0.9
            first += 0.1 * grad
            second *= 0.999
            second += 0.001 * grad**2
            rate = 0.04 * (1 - 0.9 * epoch / epochs)
            weights -= (
                rate
                * (first / (1 - 0.9**step))
                / (np.sqrt(second / (1 - 0.999**step)) + 1e-8)
            )
    return weights


@dataclass
class TfidfReader:
    vocabulary: dict[str, int]
    idf: np.ndarray
    actions: tuple[str, ...]
    weights: np.ndarray
    threshold: float

    def predict(self, pairs):
        for start in range(0, len(pairs), 512):
            x = _matrix(pairs[start : start + 512], self.vocabulary, self.idf)
            for mask in (
                _sigmoid(x @ self.weights[:-1] + self.weights[-1]) >= self.threshold
            ):
                yield Reading(frozenset(self.actions[i] for i in np.flatnonzero(mask)))

    def read(self, text, context=None):
        return next(self.predict([(text, context)]))

    def save(self, path):
        with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as f:
            np.savez_compressed(
                f,
                grams=list(self.vocabulary),
                idf=self.idf,
                actions=self.actions,
                weights=self.weights,
                threshold=self.threshold,
            )
            f.close()
            Path(f.name).replace(path)

    @classmethod
    def load(cls, path):
        with np.load(path, allow_pickle=False) as data:
            return cls(
                {g: i for i, g in enumerate(data["grams"].tolist())},
                data["idf"],
                tuple(data["actions"].tolist()),
                data["weights"],
                float(data["threshold"]),
            )


def _validation_rates(probs, threshold, actions, gold, bases):
    matches = [0, 0]
    for i, mask in enumerate(probs >= threshold):
        predicted = {actions[j] for j in np.flatnonzero(mask)}
        matches[i % 2] += normalize(predicted, bases) == gold[i // 2]
    return [n / len(gold) for n in matches]


def fit(train, validation, bases, seed):
    """Use training documents only for vocabulary, IDF and parameter fitting."""
    actions = tuple(sorted({a for row in train for a in row["gold_actions"]}))
    rng = np.random.default_rng(seed)
    pairs = [(r["text"], r["context"] if rng.random() < 0.5 else None) for r in train]
    vocab, idf = _features(pairs)
    x = _matrix(pairs, vocab, idf)
    y = np.array(
        [[a in row["gold_actions"] for a in actions] for row in train], dtype=np.float32
    )
    val = _matrix(
        [(r["text"], c) for r in validation for c in (r["context"], None)], vocab, idf
    )
    gold = [normalize(set(row["gold_actions"]), bases) for row in validation]
    best = None
    for strength in STRENGTHS:
        weights = _logistic(x, y, strength, seed)
        probs = _sigmoid(val @ weights[:-1] + weights[-1])
        for threshold in THRESHOLDS:
            rates = _validation_rates(probs, threshold, actions, gold, bases)
            if best is None or sum(rates) > sum(best["validation"]):
                best = {
                    "strength": strength,
                    "threshold": threshold,
                    "validation": rates,
                }
                winner = TfidfReader(vocab, idf, actions, weights, threshold)
    return best, winner
