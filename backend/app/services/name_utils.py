"""Normalisation helpers tuned for Indian student names and enrollment numbers.

Two different comparisons of names live here:

* ``tokenize_name`` / ``normalize_name`` feed the *similarity* score. They fold
  common transliteration variants (Aakash/Akash, Harshit/Harshith ...) so a
  spelling difference costs little. A similar name is only ever a suggestion.
* ``name_words`` / ``exact_name_keys`` decide whether a written name *is* a
  roster name, which lets a row without an enrollment number be accepted
  without a person (MatchMethod.NAME_EXACT). That comparison allows only the
  differences listed above ``SHORT_FORMS``; spelling is left as written.
"""
import itertools
import re
import unicodedata
from typing import Dict, FrozenSet, List, Tuple

TITLES = {"mr", "mrs", "ms", "miss", "shri", "smt", "dr", "prof", "kum"}

# Common transliteration variants seen in Indian university rosters. Used by
# the similarity score only, never by the exact-name check.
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
    {"mohammed", "mohammad", "muhammad", "mohd", "md"},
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

# ------------------------------------------------------------- exact names
# A row with no enrollment number is accepted automatically only when the
# written name IS one roster student's name. "Is" tolerates exactly these
# differences and nothing else:
#
#   * letter case, extra spaces, dots, hyphens and other punctuation
#     ("RAHUL  KUMAR", "Rahul-Kumar", "Rahul Kumar.");
#   * the order of the words ("Sharma Rudra" = "Rudra Sharma");
#   * a title in front of the name (Mr, Ms, Miss, Shri, Smt, Kum., Dr, Prof);
#   * the short forms Indian teachers write on mark sheets:
#       Kr / Kr.                -> Kumar, or Kumari ("Anjita Kr.")
#       Md / Md. / Mohd / Mohd. -> the Mohammad family: Mohammad, Mohammed,
#                                  Muhammad, Mohd and Md are one given name.
#
# Everything else is NOT exact and always goes to a person: spelling variants
# (Aakash/Akash), initials ("R. Khanna"), part of a name ("Rishabh"), joined or
# split words ("Harshvardhan" / "Harsh Vardhan").
#
# A short form with more than one reading is tried every way; the match is
# automatic only if exactly one roster student fits any reading, so
# "Rahul Kr." never lands on Rahul Kumar when a Rahul Kumari is also enrolled.
SHORT_FORMS: Dict[str, Tuple[str, ...]] = {
    "kr": ("kumar", "kumari"),
}
NAME_FAMILIES: Dict[str, str] = {
    "md": "mohammad",
    "mohd": "mohammad",
    "mohammad": "mohammad",
    "mohammed": "mohammad",
    "muhammad": "mohammad",
}
# A name with this many short forms is unusual; cap the readings tried.
_MAX_READINGS = 64


def strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def has_text(value) -> bool:
    """True when a cell holds a letter or a digit (in any script).

    A cell with only '-', '?' or '.' in it is how a blank is often written."""
    return any(ch.isalnum() for ch in str(value or ""))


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


def name_words(value: str) -> List[str]:
    """The words of a name for the exact comparison, spelling untouched.

    Lower case; dots, hyphens and every other punctuation mark separate words;
    titles are dropped. 'Md. Arman' -> ['md', 'arman']."""
    if not value:
        return []
    cleaned = _NON_ALNUM.sub(" ", strip_accents(str(value)).lower())
    return [word for word in cleaned.split() if word not in TITLES]


def word_readings(word: str) -> Tuple[str, ...]:
    """Every full word a written word may stand for ('kr' -> kumar, kumari)."""
    if word in SHORT_FORMS:
        return SHORT_FORMS[word]
    return (NAME_FAMILIES.get(word, word),)


def exact_name_keys(value: str) -> FrozenSet[str]:
    """Every exact-comparison form of a name: one per reading of its short forms.

    Two names are exactly the same name when their key sets share a key.
    Words are sorted, so word order does not matter.

    'Rahul Kr.'   -> {'kumar rahul', 'kumari rahul'}
    'Mohd. Asim'  -> {'asim mohammad'}
    'R. Khanna'   -> {'khanna r'}   (an initial stays an initial)
    """
    words = name_words(value)
    if not words:
        return frozenset()
    readings = [word_readings(word) for word in words]
    combos = itertools.islice(itertools.product(*readings), _MAX_READINGS)
    return frozenset(" ".join(sorted(combo)) for combo in combos)


def short_forms_used(value: str) -> List[Tuple[str, Tuple[str, ...]]]:
    """The short forms written in a name and what each may stand for, in order.

    'Rahul Kr.' -> [('kr', ('kumar', 'kumari'))]. Spellings of the Mohammad
    family other than Md / Mohd are not short forms and are not listed."""
    found = []
    for word in name_words(value):
        if word in SHORT_FORMS:
            found.append((word, SHORT_FORMS[word]))
        elif word in ("md", "mohd"):
            found.append((word, (NAME_FAMILIES[word],)))
    return found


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
