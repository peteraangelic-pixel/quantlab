"""text→feature (Etap 4): komunikaty FOMC/CPI → ustrukturyzowane cechy.

Jedyne LEGITYMNE użycie LLM w tym projekcie (DECISIONS.md): warstwa
offline, która zamienia tekst zdarzenia na liczby PRZED walidacją — nigdy
w pętli decyzji handlowej. Wyprodukowane cechy przechodzą dokładnie ten sam
walk-forward co wszystkie inne (features.py / walkforward.py); LLM niczego
nie kupuje ani nie sprzedaje.

Dwa ekstraktory o wspólnym interfejsie:

- KeywordExtractor — deterministyczny słownik jastrzębi/gołębi. To twarda
  KONTROLA BAZOWA: cechy z LLM muszą pobić słownik out-of-sample, żeby
  uzasadnić swój koszt. Zawsze dostępny, zero zależności.
- LLMExtractor — lokalny model przez endpoint OpenAI-compatible (LM Studio/
  Ollama/llama.cpp; coach.openai_compat_client). Wymusza czysty JSON,
  przycina wartości do zakresów, a na złą odpowiedź zwraca None (żadnych
  cichych zmyśleń).

Cechy (EventFeatures): stance -2..+2 (jastrzębi=+, gołębi=-), surprise 0..1
(zaskoczenie vs oczekiwania), uncertainty 0..1 (niepewność języka). Złączenie
z datami zdarzeń: events.py (load_fomc_dates / blackout_mask).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Protocol

STANCE_RANGE = (-2.0, 2.0)
UNIT_RANGE = (0.0, 1.0)


@dataclass(frozen=True)
class EventFeatures:
    """Cechy jednego komunikatu. stance: + jastrzębi (ciasna polityka,
    z reguły przeciw złotu), - gołębi. surprise/uncertainty: 0..1."""

    stance: float
    surprise: float
    uncertainty: float
    source: str  # "keyword" | "llm"

    def as_dict(self) -> dict:
        return {
            "stance": self.stance,
            "surprise": self.surprise,
            "uncertainty": self.uncertainty,
            "source": self.source,
        }


def _clamp(v: float, lo: float, hi: float) -> float:
    return min(max(float(v), lo), hi)


class Extractor(Protocol):
    def extract(self, text: str) -> EventFeatures | None: ...


# --------------------------- kontrola słownikowa ----------------------------

# Minimalne, jawne słowniki (EN — komunikaty Fed/BLS są po angielsku).
# Celowo krótkie i czytelne: to baseline, nie wyrocznia.
HAWKISH_TERMS = (
    "raise rates",
    "rate hike",
    "tighten",
    "tightening",
    "inflation remains elevated",
    "inflation pressures",
    "restrictive",
    "higher for longer",
    "above target",
    "strong labor market",
)
DOVISH_TERMS = (
    "cut rates",
    "rate cut",
    "easing",
    "accommodative",
    "inflation has eased",
    "disinflation",
    "below target",
    "weakening",
    "slowdown",
    "support the economy",
)
UNCERTAIN_TERMS = (
    "uncertain",
    "uncertainty",
    "monitor",
    "monitoring",
    "data-dependent",
    "risks are balanced",
    "may",
    "could",
)


class KeywordExtractor:
    """Baseline: zlicza trafienia słownikowe. stance = znormalizowana różnica
    (jastrzębie - gołębie), uncertainty = nasycenie słowami niepewności,
    surprise = 0 (słownik nie zna oczekiwań rynku — uczciwe zero)."""

    def extract(self, text: str) -> EventFeatures | None:
        if not text or not text.strip():
            return None
        low = text.lower()
        hawk = sum(low.count(t) for t in HAWKISH_TERMS)
        dove = sum(low.count(t) for t in DOVISH_TERMS)
        unc = sum(low.count(t) for t in UNCERTAIN_TERMS)
        total = hawk + dove
        stance = 2.0 * (hawk - dove) / total if total else 0.0
        n_words = max(len(low.split()), 1)
        uncertainty = _clamp(unc / (n_words / 100.0) / 5.0, *UNIT_RANGE)
        return EventFeatures(
            stance=_clamp(stance, *STANCE_RANGE),
            surprise=0.0,
            uncertainty=uncertainty,
            source="keyword",
        )


# ------------------------------ ekstraktor LLM ------------------------------

LLM_EXTRACT_PROMPT = """Przeanalizuj komunikat banku centralnego / raport makro.
Zwróć WYŁĄCZNIE JSON (bez komentarza):
{{"stance": <float -2..2, +2 skrajnie jastrzębi (ciasna polityka), -2 skrajnie gołębi>,
 "surprise": <float 0..1, jak bardzo treść odbiega od typowych oczekiwań>,
 "uncertainty": <float 0..1, nasycenie języka niepewnością/warunkowością>}}

Tekst:
---
{text}
---"""

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


class LLMExtractor:
    """Ekstraktor przez lokalny LLM. `client(prompt) -> str` wstrzykiwalny
    (produkcja: coach.openai_compat_client(base_url, model)). Zła odpowiedź
    -> None; wartości przycinane do zakresów. max_chars ucina wejście, żeby
    nie przekroczyć kontekstu małego modelu."""

    def __init__(self, client: Callable[[str], str], max_chars: int = 8000):
        self.client = client
        self.max_chars = max_chars

    def extract(self, text: str) -> EventFeatures | None:
        if not text or not text.strip():
            return None
        prompt = LLM_EXTRACT_PROMPT.format(text=text[: self.max_chars])
        try:
            raw = self.client(prompt)
            match = _JSON_RE.search(raw)
            if not match:
                return None
            data = json.loads(match.group(0))
            return EventFeatures(
                stance=_clamp(data["stance"], *STANCE_RANGE),
                surprise=_clamp(data["surprise"], *UNIT_RANGE),
                uncertainty=_clamp(data["uncertainty"], *UNIT_RANGE),
                source="llm",
            )
        except Exception:
            return None


def extract_batch(
    texts: dict[str, str],
    extractor: Extractor,
    fallback: Extractor | None = None,
) -> dict[str, EventFeatures]:
    """Ekstrakcja dla wielu komunikatów {klucz(np. data ISO): tekst}.

    Gdy główny ekstraktor zwróci None (zła odpowiedź LLM), używa fallbacku
    (typowo KeywordExtractor) — wynik ma wtedy source="keyword", więc w
    analizie widać, które wiersze pochodzą z którego źródła."""
    out: dict[str, EventFeatures] = {}
    for key, text in texts.items():
        feats = extractor.extract(text)
        if feats is None and fallback is not None:
            feats = fallback.extract(text)
        if feats is not None:
            out[key] = feats
    return out
