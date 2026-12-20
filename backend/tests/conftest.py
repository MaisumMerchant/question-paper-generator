from __future__ import annotations

import pytest

from qpg import models, settings
from qpg.editions import EditionPolicy


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path / "storage")
    Session = models.configure(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    with Session() as s:
        yield s


@pytest.fixture
def policy():
    return EditionPolicy(2023, {"XI": {"Physics": {"cutoff": 2023}, "Chemistry": {"cutoff": 2022}}})


TOPICS = [
    "electric current", "magnetic flux", "projectile motion", "simple harmonic motion", "thermodynamics",
    "fluid dynamics", "vectors", "rotational motion", "waves", "optics", "gravitation", "work and energy",
    "electrostatics", "capacitors", "alternating current", "nuclear physics", "semiconductors", "heat engines",
    "surface tension", "elasticity", "Doppler effect", "interference of light", "diffraction grating",
    "photoelectric effect", "atomic spectra", "transformers", "Kirchhoff's rules", "Wheatstone bridge",
]


SHORT_FORMS = [
    "Define {t}. Derive an expression for it and state the assumptions made in the derivation.",
    "A body is studied under {t}; with a value of {n} units, calculate the required quantity and show working.",
    "Differentiate between the two kinds of {t} with the help of a neat labelled diagram and examples.",
    "Why is {t} important in daily life? Give three practical applications found in modern devices.",
    "Write a short note on {t}, mentioning its SI unit, dimensions and one experiment to measure it.",
    "State the law governing {t}. Under what conditions does it fail? Explain briefly.",
]


def bank(n_mcq=30, n_short=24, n_long=8, chapters=(1, 2, 3, 4), subject="Physics", years=(2023, 2024)):
    """A synthetic, duplicate-free bank of realistic-length questions."""
    recs = []
    for i in range(n_mcq):
        t = TOPICS[i % len(TOPICS)]
        recs.append({
            "class": "XI", "subject": subject, "chapter": chapters[i % len(chapters)], "section": "A",
            "type": "mcq", "marks": 1, "years_appeared": list(years),
            "stem": f"Item {i}: which statement about {t} is correct when the system is case {i * 7 + 3}?",
            "options": [f"{t} rises {i}", f"{t} falls {i + 1}", f"no change {i + 2}", f"cannot say {i + 3}"],
        })
    for i in range(n_short):
        t = TOPICS[(i * 5) % len(TOPICS)]
        recs.append({
            "class": "XI", "subject": subject, "chapter": chapters[i % len(chapters)], "section": "B",
            "type": "short", "marks": 4, "years_appeared": list(years),
            "stem": SHORT_FORMS[i % len(SHORT_FORMS)].format(t=t, n=i * 11 + 5),
        })
    for i in range(n_long):
        t = TOPICS[(i * 3 + 1) % len(TOPICS)]
        recs.append({
            "class": "XI", "subject": subject, "chapter": chapters[i % len(chapters)], "section": "C",
            "type": "long", "marks": 10, "years_appeared": list(years),
            "stem": f"Essay {i}: discuss {t} in detail (variant {i * 13 + 2}).",
            "parts": [
                {"label": "(a)", "text": f"Explain the principle of {t} with a labelled diagram.", "marks": 6},
                {"label": "(b)", "text": f"Solve a numerical problem on {t} for case {i}.", "marks": 4},
            ],
        })
    return recs


def blueprint(mcq=12, short=8, long=3, target_pages=2):
    return {
        "header": {"institute": "LIFE EDUCATION CENTRE", "module": 3, "class": "XI", "subject": "Physics",
                   "total_marks": 50, "time": "2 hours"},
        "target_pages": target_pages,
        "sections": [
            {"code": "A", "title": "SECTION 'A' (MCQs)", "instruction": "Choose the correct answer.",
             "type": "mcq", "count": mcq},
            {"code": "B", "title": "SECTION 'B' (Short Questions)", "instruction": "Attempt any 5 questions.",
             "type": "short", "count": short},
            {"code": "C", "title": "SECTION 'C' (Detailed Questions)", "instruction": "Attempt any 2 questions.",
             "type": "long", "count": long},
        ],
    }
