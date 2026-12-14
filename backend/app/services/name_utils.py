"""Normalisation helpers tuned for Indian student names and enrollment numbers."""
import re
import unicodedata
from typing import List

TITLES = {"mr", "mrs", "ms", "miss", "shri", "smt", "dr", "prof", "kum"}

# Common transliteration variants seen in Indian university rosters.
EQUIVALENCE_GROUPS = [
    {"aakash", "akash"},
    {"siddharth", "sidharth", "siddhartha"},
    {"abhishek", "abhisek"},
    {"lakshmi", "laxmi"},
    {"pratik", "prateek"},
    {"nikhil", "nikil"},
    {"rajesh", "rajeshh"},
    {"sanjay", "sanjai"},
    {"vinay", "vinai"},
    {"neha", "neeha"},
    {"shweta", "sweta"},
    {"deepak", "dipak"},
    {"mohammed", "mohammad", "muhammad", "mohd"},
    {"kumar", "kr"},
    {"krishna", "krishn"},
    {"suresh", "sursh"},
    {"anjali", "anjli"},
    {"sneha", "snehaa"},
    {"harshit", "harshith"},
    {"gaurav", "gourav"},
]

_CANONICAL = {}
for _group in EQUIVALENCE_GROUPS:
    _root = sorted(_group)[0]
    for _variant in _group:
        _CANONICAL[_variant] = _root

_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")
_MULTISPACE = re.compile(r"\s+")


def strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_enrollment(value: str) -> str:
    """Uppercase, strip separators. Enrollment numbers are compared on this form."""
    if value is None:
        return ""
    cleaned = strip_accents(str(value)).upper()
    cleaned = re.sub(r"[^A-Z0-9]", "", cleaned)
    return cleaned


def confusable_enrollment(value: str) -> str:
    """Collapse characters that are routinely mistyped or mis-OCR'd."""
    folded = normalize_enrollment(value)
    table = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2"})
    return folded.translate(table)


def tokenize_name(value: str) -> List[str]:
    if not value:
        return []
    cleaned = strip_accents(str(value)).lower()
    cleaned = cleaned.replace(".", " ").replace("-", " ")
    cleaned = _NON_ALNUM.sub(" ", cleaned)
    cleaned = _MULTISPACE.sub(" ", cleaned).strip()
    tokens = [t for t in cleaned.split(" ") if t and t not in TITLES]
    return [_CANONICAL.get(t, t) for t in tokens]


def normalize_name(value: str) -> str:
    """Sorted canonical token string, so word order never affects the comparison."""
    return " ".join(sorted(tokenize_name(value)))


def initials_expandable(file_name: str, roster_name: str) -> bool:
    """True when 'A. Sharma' plausibly refers to 'Ankit Sharma'."""
    file_tokens = tokenize_name(file_name)
    roster_tokens = tokenize_name(roster_name)
    if not file_tokens or not roster_tokens:
        return False
    short = [t for t in file_tokens if len(t) == 1]
    if not short:
        return False
    long_file = [t for t in file_tokens if len(t) > 1]
    if not all(any(rt == lt for rt in roster_tokens) for lt in long_file):
        return False
    roster_initials = {t[0] for t in roster_tokens}
    return all(t in roster_initials for t in short)
