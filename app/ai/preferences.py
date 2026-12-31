"""Learn from the user's own approvals and refusals: a small, explainable score adjustment."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Iterable

from app.ai.job_filter import normalize_title

MAX_ADJUST = 10
_MIN_DECISIONS = 6
_MIN_EVIDENCE = 3
_STOPWORDS = {
    "de", "da", "do", "das", "dos", "em", "para", "e", "a", "o", "com", "na", "no", "vaga", "pessoa", "the",
    "sao", "paulo", "sp", "hibrido", "remoto", "presencial",
}


def _features(opp: dict[str, Any]) -> set[str]:
    words = {w for w in normalize_title(opp["title"]).split() if len(w) > 1 and w not in _STOPWORDS}
    features = {f"palavra “{w}”" for w in words}
    features.add(f"área {opp['category']}")
    features.add(f"modalidade {opp['modality']}")
    company = opp["company_or_org"].strip()
    if company and "empresa via" not in company.lower():
        features.add(f"empresa {company}")
    return features


class PreferenceModel:
    """Compares how often each trait shows up in approved versus ignored jobs."""

    def __init__(self, approved: Iterable[dict[str, Any]], ignored: Iterable[dict[str, Any]]) -> None:
        self._liked: Counter[str] = Counter()
        self._disliked: Counter[str] = Counter()
        self._n_liked = self._n_disliked = 0
        for opp in approved:
            self._n_liked += 1
            self._liked.update(_features(opp))
        for opp in ignored:
            self._n_disliked += 1
            self._disliked.update(_features(opp))

    @property
    def ready(self) -> bool:
        """Both kinds of decision are needed; otherwise every trait would look good (or bad)."""
        enough = self._n_liked + self._n_disliked >= _MIN_DECISIONS
        return enough and self._n_liked > 0 and self._n_disliked > 0

    def adjustment(self, opp: dict[str, Any]) -> dict[str, Any]:
        if not self.ready:
            return {"adjust": 0, "reasons": []}
        weights: list[tuple[float, str]] = []
        for feature in _features(opp):
            liked, disliked = self._liked[feature], self._disliked[feature]
            if liked + disliked < _MIN_EVIDENCE:
                continue
            liked_rate = (liked + 1) / (self._n_liked + 2)
            disliked_rate = (disliked + 1) / (self._n_disliked + 2)
            weights.append((math.log(liked_rate / disliked_rate), feature))
        total = round(3 * sum(weight for weight, _ in weights))
        adjust = max(-MAX_ADJUST, min(MAX_ADJUST, total))
        same_side = [(w, f) for w, f in weights if adjust and (w > 0) == (adjust > 0) and abs(w) > 0.2]
        same_side.sort(key=lambda item: (-abs(item[0]), item[1]))
        verb = "você costuma aprovar" if adjust > 0 else "você costuma recusar"
        return {"adjust": adjust, "reasons": [f"{verb}: {feature}" for _, feature in same_side[:3]]}
