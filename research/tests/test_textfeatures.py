"""Testy text→feature: baseline słownikowy rozróżnia ton, LLMExtractor
parsuje/przycina/odmawia na śmieciach, fallback w extract_batch."""

from quantlab_research.textfeatures import (
    EventFeatures,
    KeywordExtractor,
    LLMExtractor,
    extract_batch,
)

HAWKISH_TEXT = (
    "The Committee decided to raise rates by 50 basis points. Inflation "
    "remains elevated and inflation pressures persist. The stance of policy "
    "will remain restrictive, higher for longer, given the strong labor market."
)
DOVISH_TEXT = (
    "The Committee decided on a rate cut of 25 basis points. Inflation has "
    "eased and disinflation continues amid a broader slowdown. Policy will "
    "turn accommodative to support the economy."
)
UNCERTAIN_TEXT = (
    "The outlook is uncertain. The Committee may adjust policy and could act "
    "if needed; it will continue monitoring incoming data. Risks are balanced "
    "but uncertainty remains elevated. We stay data-dependent."
)


def test_keyword_jastrzebi_vs_golebi():
    kw = KeywordExtractor()
    hawk = kw.extract(HAWKISH_TEXT)
    dove = kw.extract(DOVISH_TEXT)
    assert hawk is not None and dove is not None
    assert hawk.stance > 0.5
    assert dove.stance < -0.5
    assert hawk.source == "keyword"


def test_keyword_niepewnosc():
    kw = KeywordExtractor()
    unc = kw.extract(UNCERTAIN_TEXT)
    plain = kw.extract(HAWKISH_TEXT)
    assert unc is not None and plain is not None
    assert unc.uncertainty > plain.uncertainty


def test_keyword_pusty_tekst():
    assert KeywordExtractor().extract("") is None
    assert KeywordExtractor().extract("   ") is None


def test_keyword_neutralny_bez_trafien():
    f = KeywordExtractor().extract("The weather was nice in Kansas today.")
    assert f is not None
    assert f.stance == 0.0
    assert f.surprise == 0.0  # słownik nie zna oczekiwań — uczciwe zero


def test_llm_parsuje_i_przycina():
    def fake(prompt: str) -> str:
        return 'Wynik: {"stance": 7.0, "surprise": 0.4, "uncertainty": -3}'

    f = LLMExtractor(fake).extract(HAWKISH_TEXT)
    assert f is not None
    assert f.stance == 2.0  # przycięte z 7.0
    assert f.surprise == 0.4
    assert f.uncertainty == 0.0  # przycięte z -3
    assert f.source == "llm"


def test_llm_odmawia_na_smieciach():
    assert LLMExtractor(lambda _: "nie umiem").extract(HAWKISH_TEXT) is None
    assert LLMExtractor(lambda _: '{"stance": "brak"}').extract(HAWKISH_TEXT) is None


def test_llm_ucina_dlugi_tekst():
    seen = {}

    def spy(prompt: str) -> str:
        seen["len"] = len(prompt)
        return '{"stance": 0, "surprise": 0, "uncertainty": 0}'

    LLMExtractor(spy, max_chars=100).extract("x" * 50_000)
    assert seen["len"] < 1000  # tekst ucięty do max_chars + szablon


def test_batch_z_fallbackiem():
    def broken_llm(prompt: str) -> str:
        return "błąd modelu"

    texts = {"2022-03-16": HAWKISH_TEXT, "2024-09-18": DOVISH_TEXT}
    out = extract_batch(
        texts, LLMExtractor(broken_llm), fallback=KeywordExtractor()
    )
    assert set(out) == set(texts)
    # wszystko poszło fallbackiem — widać źródło
    assert all(f.source == "keyword" for f in out.values())
    assert out["2022-03-16"].stance > 0 > out["2024-09-18"].stance


def test_batch_bez_fallbacku_pomija_bledy():
    out = extract_batch(
        {"a": HAWKISH_TEXT}, LLMExtractor(lambda _: "śmieć"), fallback=None
    )
    assert out == {}


def test_event_features_as_dict():
    f = EventFeatures(1.0, 0.2, 0.3, "llm")
    d = f.as_dict()
    assert d == {"stance": 1.0, "surprise": 0.2, "uncertainty": 0.3, "source": "llm"}
