from qpg.dedup import Candidate, Deduplicator, Fingerprint
from qpg.normalize import mask_numbers, normalize


def fp(text, lang="en"):
    return Fingerprint.of(text, lang)


def classify(new, existing, lang="en"):
    cands = [Candidate(f"q{i}", f"c{i}", fp(t, lang)) for i, t in enumerate(existing)]
    return Deduplicator().classify(fp(new, lang), cands)


def test_normalize_whitespace_case_punctuation():
    assert normalize("  Define   Ohm's LAW. ") == normalize("define ohm s law")


def test_normalize_keeps_decimals():
    assert "1.6" in normalize("charge is 1.6 x 10^-19 C")


def test_urdu_arabic_letter_forms_unify():
    arabic_forms = "\u0643\u064a\u0627"  # kaf, arabic yeh, alef
    urdu_forms = "\u06a9\u06cc\u0627"
    assert normalize(arabic_forms, "ur") == normalize(urdu_forms, "ur")


def test_urdu_diacritics_ignored():
    assert normalize("\u0642\u064e\u0644\u0645", "ur") == normalize("\u0642\u0644\u0645", "ur")


def test_sindhi_keeps_heh():
    assert "\u0647" in normalize("\u0647", "sd")


def test_eastern_digits():
    assert normalize("\u06f2\u06f0\u06f2\u06f4", "ur") == "2024"


def test_mask_numbers():
    assert mask_numbers(normalize("A 20 m wire of area 1.5 mm2")) == "a <num> m wire of area <num> mm <num>"


def test_exact_duplicate():
    m = classify("Define electric current.", ["define  ELECTRIC current"])
    assert m.kind == "exact" and not m.stores_new_row


def test_template_numbers_swapped():
    m = classify(
        "A gas at 300 K occupies 2 litres at 1 atm. Find the volume at 4 atm.",
        ["A gas at 250 K occupies 5 litres at 2 atm. Find the volume at 3 atm."],
    )
    assert m.kind == "template" and m.stores_new_row


def test_loose_variant():
    m = classify(
        "State and explain Newton's second law of motion with an example.",
        ["State and explain Newton's second law of motion. Give one example."],
    )
    assert m.kind in ("loose", "near_exact")


def test_distinct():
    m = classify("Define electric current.", ["What is a semiconductor diode?"])
    assert m.kind == "distinct" and m.candidate is None


def test_near_exact_typo_is_merged():
    m = classify(
        "Explain the working of a step-up transformer with the help of a neat labelled diagram.",
        ["Explain the working of a step up transformer with help of a neat labelled diagram."],
    )
    assert m.kind == "near_exact" and not m.stores_new_row
