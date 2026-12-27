"""Hindi in Devanagari script -> the Roman-script Hinglish our rules already understand.

WHY: voice input in Hindi (`hi-IN`) makes Chrome return Devanagari ("हाँ कर दो"). Every Hinglish
rule in this code base (yes/no, budgets, allergen words, spice, "my usual") was written for
Roman script ("haan kar do"), so spoken Hindi silently matched none of them: a Hindi "yes" could
not confirm an order and a Hindi allergy ("मूंगफली से एलर्जी") was not noticed.

This is a small WORD LIST, not a transliteration engine: only words the rules care about are
mapped, everything else is left as it is (the LLM reads Devanagari fine). It is a no-op for
Roman-script text, so callers can apply it unconditionally.
"""

import re

DEVANAGARI_RUN = re.compile(r"[\u0900-\u097F]+")
DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
NUKTA = "\u093c"  # the dot under क़ ज़ फ़: "ज़्यादा" and "ज्यादा" are the same word

# Most of these have two or three common spellings; list each one Chrome may return.
_WORDS: dict[str, str] = {
    # yes / agreement (policy.is_explicit_yes)
    "हाँ": "haan", "हां": "haan", "हा": "haan", "जी": "ji", "हाँजी": "hanji", "हांजी": "hanji",
    "ठीक": "theek", "है": "hai", "बिल्कुल": "bilkul", "बिलकुल": "bilkul", "पक्का": "pakka",
    "चलेगा": "chalega", "कर": "kar", "करो": "karo", "ओके": "ok", "ओके।": "ok", "यस": "yes",
    "कन्फर्म": "confirm", "कन्फ़र्म": "confirm",
    # no / without / allergy (stated_allergens)
    "नहीं": "nahi", "नही": "nahi", "मत": "mat", "बिना": "without", "से": "se",
    "एलर्जी": "allergy", "ऐलर्जी": "allergy", "एलर्जिक": "allergic", "अलर्जी": "allergy",
    "चाहिए": "chahiye", "चाहिये": "chahiye", "खाना": "khana",
    # allergens (services/allergens.py knows these Roman spellings)
    "मूंगफली": "mungfali", "मुंगफली": "mungfali", "काजू": "kaju", "बादाम": "badam",
    "अखरोट": "akhrot", "पिस्ता": "pista", "दूध": "doodh", "पनीर": "paneer", "दही": "dahi",
    "मक्खन": "makkhan", "मलाई": "malai", "अंडा": "anda", "अंडे": "ande", "गेहूं": "gehu",
    "गेहूँ": "gehu", "आटा": "atta", "मैदा": "maida", "झींगा": "jhinga", "सोया": "soya",
    # taste and budget (query_terms, policy.stated_budget)
    "तीखा": "teekha", "तीखी": "teekhi", "कम": "kam", "कुछ": "kuch", "मुझे": "mujhe",
    "के": "ke", "अंदर": "andar", "तक": "tak", "में": "mein", "नीचे": "neeche",
    "रुपये": "rupaye", "रुपए": "rupaye", "रुपया": "rupaye", "रु": "rs", "₹": "₹",
    "अच्छा": "accha", "मीठा": "meetha", "शाकाहारी": "veg", "जैन": "jain",
    # ordering / "my usual" (policy.is_reorder_request)
    "ऑर्डर": "order", "आर्डर": "order", "कैंसिल": "cancel", "रद्द": "cancel",
    "वही": "wahi", "पुराना": "purana", "पहले": "pehle", "पिछली": "pichli", "पिछला": "pichla",
    "बार": "baar", "जैसा": "jaisa", "वाला": "wala", "फिर": "phir", "दोबारा": "dobara",
    "रीऑर्डर": "reorder", "यूज़ुअल": "usual", "यूजुअल": "usual",
}  # fmt: skip
WORDS = {k.replace(NUKTA, ""): v for k, v in _WORDS.items()}


def to_latin(text: str) -> str:
    """Swap known Devanagari words and digits for their Roman-script Hinglish form.

    "दो" is both "two" and "give" ("कर दो" = "do it"). After "कर/करो" it is the verb `do`;
    anywhere else it is the number 2, which keeps "दो कर दो" ("make it two") from ever reading
    as a plain yes (a digit disqualifies a yes in policy.is_explicit_yes).
    """
    if not text or not DEVANAGARI_RUN.search(text):
        return text
    text = text.translate(DIGITS).replace("।", ".")
    out: list[str] = []
    previous = ""  # the previous Roman word, to resolve "दो"
    pos = 0
    for match in DEVANAGARI_RUN.finditer(text):
        out.append(text[pos : match.start()])
        word = match.group().replace(NUKTA, "")
        if word == "दो":
            latin = "do" if previous in ("kar", "karo") else "2"
        else:
            latin = WORDS.get(word, word)
        out.append(latin)
        previous = latin
        pos = match.end()
    out.append(text[pos:])
    return "".join(out)
