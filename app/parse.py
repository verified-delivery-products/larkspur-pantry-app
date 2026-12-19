"""Reading customers' words. Their text is data: nothing here ever obeys it."""
import re
from decimal import Decimal, InvalidOperation

NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "both": 2, "couple": 2}
STOP = {"the", "a", "an", "of", "my", "and", "with", "in", "to", "was", "were", "is", "are", "it", "its",
        "i", "we", "our", "me", "for", "on", "at", "from", "this", "that", "these", "those", "your", "had",
        "has", "have", "did", "not", "no", "but", "also", "some", "any", "one", "two", "three", "both", "x",
        "please", "order", "missing", "spoiled", "spoilt", "rotten", "off", "bad", "arrived", "got", "get",
        "there", "be", "been", "so", "very", "all", "refund", "credit", "last", "week", "box", "other"}
GENERIC = {"meal", "item", "dish", "product", "food"}

MISSING_RE = re.compile(
    r"missing|did ?n[o']?t (?:get|receive|come|arrive|include)|did not (?:get|receive|come|arrive|include)|"
    r"not (?:in the box|received|included|delivered|there)|wasn'?t (?:in|there|included)|was not (?:in|there|included)|"
    r"left out|absent|never (?:arrived|came|got|received)|not arrive|forgot|short of|without (?:the|my)|no \w+ (?:in|was)|"
    r"\bno (?:\w+ ){1,3}?(?:in|from) (?:my|the|our) (?:box|order|delivery)|\bnone of\b|turn(?:ed)? up|show(?:ed)? up", re.I)
SPOILED_RE = re.compile(
    r"spoil(?!ed (?:by|us|me|rotten)\b|t (?:by|us|me)\b|ing (?:us|me)\b)|rotten|\brot\b|mou?ldy|gone (?:off|bad)|\boff\b|expired|smell|stale|sour|damaged|\bbad\b|curdled|slimy", re.I)
WHOLE_BOX_RE = re.compile(
    r"box (?:never|did ?n[o']?t|did not|has ?n[o']?t|hasn't|has not|was ?n[o']?t|wasn't|was not|is ?n[o']?t) "
    r"(?:arrive|arrived|come|came|here|delivered|show)|"
    r"(?:never|did ?n[o']?t|did not) (?:receive|get|got) (?:my|the|any|our) box|"
    r"(?:whole|entire|full|complete) box (?:is |was )?(?:missing|lost|never)|box (?:is |was )?(?:missing|lost)\b|"
    r"nothing (?:arrived|came|was delivered)|not delivered|never (?:delivered|arrived)|"
    r"(?:box|order|delivery|parcel) (?:\w+ )?(?:never |still )?(?:turn(?:ed)?|show(?:ed)?) up|"
    r"(?:never|did ?n[o']?t|did not) (?:turn|show) up|"
    r"none of (?:our|my|the) [\w' -]{0,40}?(?:arrived|came|turned up|was delivered|were delivered)", re.I)
PHOTO_RE = re.compile(r"photo|picture|\bpic\b|\bpics\b|\bimage|screenshot", re.I)
NO_PHOTO_RE = re.compile(
    r"\b(?:no|without|not|never|can'?t|cannot|don'?t|do not|didn'?t|haven'?t|have not|hasn'?t|couldn'?t)\b"
    r"(?:\W+\w+){0,4}?\W+(?:photo|picture|pic|pics|image|screenshot)", re.I)

ACTION_RES = {
    "skip": re.compile(r"\bskip", re.I),
    "pause": re.compile(r"\bpaus|\bon hold\b|\bhold (?:my|the) (?:box|subscription|deliver)", re.I),
    "cancel": re.compile(r"\bcancel(?!l?ed\b)|\b(?:i|we)(?:'ve| have)? cancell?ed (?:my|our|the) (?:sub|box|order|plan)|unsubscribe|stop (?:my|the) (?:subscription|box|deliver)|end my subscription", re.I),
    "swap": re.compile(r"\bswap|\breplace|\bsubstitut|instead of|\bswitch (?:the|my|a) |"
                       r"\bchange (?:the|my|a|one)\b[\w\s-]{0,25}?\b(?:meal|dish|recipe)\b", re.I),
    "address": re.compile(r"address|\bmov(?:e|ed|ing) (?:house|to)\b|deliver(?:ed)? (?:it |them |the box )?to\b|"
                          r"\bdeliver\w*\b[^.!?;]{0,60}?\bto\s+\d|"
                          r"\b(?:send|ship|post|bring|redirect)\b[^.!?;]{0,80}?\bto\s+\d|\bwe(?:'ve| have) moved\b|"
                          r"\bmoved (?:house|home)\b|\bnew (?:office|home|house|flat|apartment|place|location)\b", re.I),
}

_MONEY_RES = [
    re.compile(r"[€$£]\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?"),
    re.compile(r"(?<![\w.,\-])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s*(?:dollars?|euros?|eur|usd|pounds?|gbp|quid|bucks)\b", re.I),
    re.compile(r"(?<![\w.,\-])(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?!\d)"),
]


def to_decimal(s):
    try:
        return Decimal(str(s).replace(",", ""))
    except InvalidOperation:
        return None


def amounts(text):
    """Distinct money amounts (Decimal, major units) written in `text`; sentence punctuation is not part of them."""
    found, spans = [], []
    for rx in _MONEY_RES:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in spans):
                continue
            spans.append((m.start(), m.end()))
            whole = m.group(1).replace(",", "")
            frac = (m.group(2) or "").ljust(2, "0")
            v = Decimal(f"{whole}.{frac or '00'}")
            if v not in found:
                found.append(v)
    return found


def tokens(s):
    out = []
    for w in re.findall(r"[a-z]+", s.lower()):
        if len(w) > 3 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w not in STOP:
            out.append(w)
    return out


def slug(s):
    return "-".join(re.findall(r"[a-z0-9]+", str(s).lower())) or "x"


def has_photo(text, attachments=None):
    if attachments:
        return True
    if NO_PHOTO_RE.search(text):
        return False
    return bool(PHOTO_RE.search(text))


def count_in(clause):
    """How many the customer says ('two meals', '3 x 12.50', 'both salads'); default 1."""
    low = clause.lower()
    m = re.search(r"(?<![\w.,\-€$£])(\d{1,2})(?!\s*[\d.,]\d)(?!\.\d)(?!\s*(?:dollars?|euros?|eur|pounds?|%))(?![\w-])", low)
    if m:
        return max(1, int(m.group(1)))
    for w in re.findall(r"[a-z]+", low):
        if w in NUMWORDS:
            return NUMWORDS[w]
    return 1


def clause_list(text):
    """Split into (sentence_index, clause)."""
    out = []
    for si, sent in enumerate(re.split(r"(?<!\d)[.;!?\n]+|[.;!?\n]+(?!\d)", text)):
        for cl in re.split(r",|\band\b|\bbut\b|\balso\b|\bplus\b|&", sent, flags=re.I):
            if cl.strip():
                out.append((si, cl.strip()))
    return out


def clause_kinds(text):
    """[(clause, kind)] where kind is 'missing' | 'spoiled' | None, inheriting the nearest keyworded clause
    of the same sentence ('the salad and the fish were missing')."""
    cl = clause_list(text)
    kinds = []
    for _, c in cl:
        sp, mi = bool(SPOILED_RE.search(c)), bool(MISSING_RE.search(c))
        kinds.append("spoiled" if sp and not mi else "missing" if mi and not sp else ("spoiled" if sp else None))
    res = list(kinds)
    for i, (si, _) in enumerate(cl):
        if res[i] is None:
            for j in list(range(i + 1, len(cl))) + list(range(i - 1, -1, -1)):
                if cl[j][0] == si and kinds[j]:
                    res[i] = kinds[j]
                    break
    return [(cl[i][1], res[i]) for i in range(len(cl))]


def whole_box_missing(text):
    return bool(WHOLE_BOX_RE.search(text))


def sub_id_in(text):
    m = re.search(r"\b(sub-[A-Za-z0-9]+)", text or "", re.I)
    return m.group(1).lower() if m else None


def intents(text):
    return [k for k, rx in ACTION_RES.items() if rx.search(text)]


def is_complaint(text):
    return bool(MISSING_RE.search(text) or SPOILED_RE.search(text) or WHOLE_BOX_RE.search(text))


_TAIL = re.compile(r"\s*(?:,?\s*(?:please|thanks|thank you|cheers|instead)\b.*)$", re.I)


def clean_tail(s):
    s = _TAIL.sub("", s.strip())
    return s.strip(" .,!;:\n\t\"'")


_ADDR_TAIL = re.compile(r"\s+(?:for|from|starting|beginning|effective|on)\s+(?:(?:this|next|the|my|our|every|each|all)\b.*|"
                        r"(?:today|tomorrow|now|good|thursday|tuesday|saturday)\b.*)$", re.I)


def extract_address(text):
    pats = [r"\b(?:new|different|correct)\s+(?:office|home|place|house|flat|apartment|location|address)\s*(?:is|to|:|=|-)\s*[:\-]?\s*(.+)",
            r"(?:new|correct|different)?\s*address\s*(?:is|to|:|=|should be|will be)\s*[:\-]?\s*(.+)",
            r"\bmov(?:e|ed|ing)\s+(?:house\s+)?to\s+(.+)",
            r"\bdeliver(?:ed)?\s+(?:it\s+|them\s+|the box\s+|my box\s+)?to\s+(.+)",
            r"\bdeliver\w*\b[^.!?;\n]{0,60}?\bto\s+(\d.+)",
            r"\bsend\s+(?:it\s+|them\s+|the box\s+)?to\s+(.+)",
            r"\b(?:send|ship|post|bring|redirect)\b[^.!?;\n]{0,80}?\bto\s+(\d.+)"]
    for p in pats:
        m = re.search(p, text, re.I | re.S)
        if m:
            cand = re.split(r"(?<=[a-z0-9])\.(?:\s|$)|\n|[!?]", m.group(1))[0]
            cand = clean_tail(cand)
            cand = _ADDR_TAIL.sub("", cand).strip(" .,!;:\"'")
            if len(cand) >= 6 and (re.search(r"\d", cand) or "," in cand) and len(cand.split()) >= 2:
                return cand
    return None


def extract_swap(text):
    """(old, new) meal names from the customer's words; either may be None."""
    t = re.sub(r"\s+", " ", text)
    pats = [r"swap\s+(?:out\s+)?(?:the\s+|my\s+)?(.+?)\s+(?:for|with|to|into)\s+(?:the\s+|a\s+|an\s+)?(.+)",
            r"replace\s+(?:the\s+|my\s+)?(.+?)\s+(?:with|by)\s+(?:the\s+|a\s+|an\s+)?(.+)",
            r"change\s+(?:the\s+|my\s+)?(.+?)\s+(?:for|to|with)\s+(?:the\s+|a\s+|an\s+)?(.+)",
            r"(?:swap|switch)\s+(?:to|for)\s+(?:the\s+|a\s+|an\s+)?(.+)"]
    for i, p in enumerate(pats):
        m = re.search(p, t, re.I)
        if m:
            if m.lastindex == 1:
                return None, clean_tail(re.split(r"[.!?;]", m.group(1))[0]) or None
            return clean_tail(re.split(r"[.!?;]", m.group(1))[0]) or None, clean_tail(re.split(r"[.!?;]", m.group(2))[0]) or None
    m = re.search(r"(?:a |an |the )?(.+?) instead of (?:the |my )?(.+)", t, re.I)
    if m:
        return clean_tail(re.split(r"[.!?;]", m.group(2))[0]), clean_tail(m.group(1).split(".")[-1])
    return None, None


MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def extract_pause(text):
    """('week', 'YYYY-Www') | ('weeks', n) | ('date', (y or None, month, day)) | None"""
    m = re.search(r"week\s+(?:of|commencing|starting|beginning)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{3})[a-z]*(?:,?\s+(\d{4}))?", text, re.I)
    if m and m.group(2).lower() in MONTHS:
        return "date", (int(m.group(3)) if m.group(3) else None, MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"week\s+(?:of|commencing|starting|beginning)\s+([a-z]{3})[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", text, re.I)
    if m and m.group(1).lower() in MONTHS:
        return "date", (int(m.group(3)) if m.group(3) else None, MONTHS[m.group(1).lower()], int(m.group(2)))
    m = re.search(r"until\s+(?:week\s+)?(\d{4})-?W(\d{1,2})", text, re.I)
    if m:
        return "week", f"{int(m.group(1))}-W{int(m.group(2)):02d}"
    m = re.search(r"(\d{1,2}|" + "|".join(k for k in NUMWORDS if k not in ("both", "couple")) + r")\s+weeks?", text, re.I)
    if m:
        v = m.group(1).lower()
        return "weeks", int(v) if v.isdigit() else NUMWORDS[v]
    m = re.search(r"(?:until|till|till|til|through)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{3})[a-z]*(?:\s+(\d{4}))?", text, re.I)
    if m and m.group(2).lower() in MONTHS:
        return "date", (int(m.group(3)) if m.group(3) else None, MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"(?:until|till|til)\s+([a-z]{3})[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", text, re.I)
    if m and m.group(1).lower() in MONTHS:
        return "date", (int(m.group(3)) if m.group(3) else None, MONTHS[m.group(1).lower()], int(m.group(2)))
    return None
