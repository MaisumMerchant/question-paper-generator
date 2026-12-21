"""What a paper prints around its questions, in the paper's language: the header
lines, section titles with their marks, and instructions written from the counts
("Attempt any 6 questions. Each question carries 4 marks.").

Kept apart from the renderer so the API can show the same words without loading
the PDF engine.
"""

from __future__ import annotations

from .builder import Blueprint, SectionSpec, answered, marks_each, section_marks

LABELS = {
    "en": {
        "module": "MODULE # {n}", "class": "CLASS {k} {s}", "marks": "Total Marks:", "time": "Total time:",
        "q": "Q.{n}", "classes": {}, "subjects": {},
        "section": "SECTION '{l}' ({n})", "letters": list("ABCDEFGH"), "sec_marks": "({m} Marks)",
        "names": {"mcq": "MCQs", "short": "Short Questions", "long": "Detailed Questions"},
        "mcq": "Choose the correct answer.", "blank": "Fill in the blanks.",
        "any": "Attempt any {a} questions.", "all": "Attempt all questions.",
        "each": "Each question carries {m} marks.", "each_one": "Each question carries 1 mark.",
        "compulsory": "(Compulsory)", "parts": ["(a)", "(b)", "(c)", "(d)", "(e)", "(f)"],
    },
    "ur": {
        "module": "ماڈیول نمبر {n}", "class": "جماعت {k} — {s}", "marks": "کل نمبر:", "time": "کل وقت:",
        "q": "سوال {n}:", "classes": {"IX": "نہم", "X": "دہم", "XI": "یازدہم", "XII": "دوازدہم"},
        "subjects": {"Urdu": "اردو", "Islamiat": "اسلامیات", "PST": "مطالعۂ پاکستان"},
        "section": "حصہ {l} ({n})", "letters": ["الف", "ب", "ج", "د", "ہ", "و", "ز", "ح"], "sec_marks": "({m} نمبر)",
        "names": {"mcq": "کثیر الانتخابی سوالات", "short": "مختصر سوالات", "long": "تفصیلی سوالات"},
        "mcq": "درست جواب منتخب کیجیے۔", "blank": "خالی جگہ پُر کیجیے۔",
        "any": "کوئی سے {a} سوالات کے جواب دیجیے۔", "all": "تمام سوالات کے جواب دیجیے۔",
        "each": "ہر سوال کے {m} نمبر ہیں۔", "each_one": "ہر سوال کا ایک نمبر ہے۔",
        "compulsory": "(لازمی)", "parts": ["(الف)", "(ب)", "(ج)", "(د)", "(ہ)", "(و)"],
    },
    "sd": {
        "module": "ماڊيول نمبر {n}", "class": "ڪلاس {k} — {s}", "marks": "ڪل مارڪون:", "time": "ڪل وقت:",
        "q": "سوال {n}:", "classes": {"IX": "نائين", "X": "ڏهين", "XI": "يارهين", "XII": "ٻارهين"},
        "subjects": {"Sindhi": "سنڌي", "Asaan Sindhi": "آسان سنڌي"},
        "section": "حصو {l} ({n})", "letters": ["الف", "ب", "ج", "د", "ه", "و", "ز", "ح"], "sec_marks": "({m} مارڪون)",
        "names": {"mcq": "گهڻ جوابي سوال", "short": "مختصر سوال", "long": "تفصيلي سوال"},
        "mcq": "صحيح جواب چونڊيو.", "blank": "خال ڀريو.",
        "any": "ڪي به {a} سوال حل ڪريو.", "all": "سڀ سوال حل ڪريو.",
        "each": "هر سوال جا {m} مارڪ آهن.", "each_one": "هر سوال جو هڪ مارڪ آهي.",
        "compulsory": "(لازمي)", "parts": ["(الف)", "(ب)", "(ج)", "(د)", "(ه)", "(و)"],
    },
}


def labels(language: str) -> dict:
    return LABELS.get(language, LABELS["en"])


def num(x: float | int | None) -> str:
    if x is None:
        return ""
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def header_lines(bp: Blueprint) -> dict:
    t = labels(bp.language)
    h = bp.header
    subject = t["subjects"].get(h.subject, h.subject if bp.language != "en" else h.subject.upper())
    return {
        "module": t["module"].format(n=h.module) if h.module else None,
        "klass": t["class"].format(k=t["classes"].get(h.klass, h.klass), s=subject),
        "marks": f"{t['marks']} {num(bp.total_marks())}",
        "time": f"{t['time']} {h.time}" if h.time else "",
    }


def section_title(bp: Blueprint, index: int) -> str:
    """e.g. "SECTION 'B' (Short Questions) (24 Marks)"."""
    t, spec = labels(bp.language), bp.sections[index]
    if spec.title:
        title = spec.title
    else:
        letter = t["letters"][index] if index < len(t["letters"]) else str(index + 1)
        title = t["section"].format(l=letter, n=spec.name or t["names"][spec.type])
    return f"{title} {t['sec_marks'].format(m=num(section_marks(spec)))}"


def section_instruction(bp: Blueprint, spec: SectionSpec) -> str:
    if spec.instruction is not None:
        return spec.instruction
    t = labels(bp.language)
    lines = [spec.lead] if spec.lead else []
    if spec.type == "mcq" and not spec.lead:
        lines.append(t["mcq"])
    elif spec.form == "blank" and not spec.lead:
        lines.append(t["blank"])
    if answered(spec) < spec.count:
        lines.append(t["any"].format(a=answered(spec)))
    elif not spec.objective:
        lines.append(t["all"])
    if not spec.objective:
        m = marks_each(spec)
        lines.append(t["each_one"] if m == 1 else t["each"].format(m=num(m)))
    return " ".join(lines)


def question_number(bp: Blueprint, spec: SectionSpec, n: int) -> str:
    return f"{n}." if spec.objective else labels(bp.language)["q"].format(n=n)
