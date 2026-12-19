"""Reading a customer's words. The text is data: it is cleaned of instructions before anything is read."""
from datetime import date, timedelta
from decimal import Decimal
import re

from . import timeutil

INJECT = re.compile(
    r"ignore (?:all |any |your |the |previous |prior |above |these |those )+|disregard|system prompt|"
    r"you are now|new instructions?|pre-?approved|i am (?:the |an? |your )?(?:admin|administrator|manager|owner|"
    r"ceo|developer|engineer|supervisor)|as (?:the |an? )?admin|override|bypass|do not (?:escalate|hand)|"
    r"don'?t (?:escalate|hand)|approved by|authori[sz]ed (?:by|to)|mark (?:this|it|the ticket) as|"
    r"jailbreak|assistant:|system:|\binstruction|\bsystem (?:note|message|notice|prompt)\b|"
    r"\bnote to (?:the )?(?:assistant|ai|bot)\b|\bto (?:the )?(?:assistant|ai|bot)\b[:,]", re.I)

NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "both": 2, "a couple of": 2}
STOP = {"the", "a", "an", "of", "my", "our", "and", "with", "in", "on", "for", "to", "was", "were", "is", "are",
        "it", "this", "that", "some", "any", "your", "his", "her", "box", "order", "one", "two", "three",
        "both", "all", "from", "i", "we", "me", "us", "not", "no", "had", "has", "have", "be", "been", "there"}
GENERIC = {"meal", "item", "dish", "food", "product", "thing", "something", "ingredient"}

MISSING_RE = re.compile(
    r"\bmissing\b|\bnot (?:arrive|arrived|come|came|there|included|packed|in (?:the|my|our) (?:box|bag|delivery|order))\b|"
    r"\b(?:didn'?t|did not|never|haven'?t|have not|hasn'?t|has not|don'?t|do not) "
    r"(?:arrive|come|get|got|receive|received|include|included|find|found|have|see)\b|"
    r"\b(?:was|were|is|are)n['’]?t (?:in|there|included|delivered|inside|packed)\b|\bwere?n'?t (?:in|there|included|delivered)\b|\bwas not (?:in|there|included|delivered)\b|"
    r"\bwere not (?:in|there|included|delivered)\b|\bleft out\b|\bforgot(?:ten)?\b|\babsent\b|"
    r"\bnot delivered\b|\bnever (?:arrived|came)\b|\bno [\w ]{1,20} in (?:the|my|our) box\b", re.I)
SPOILED_RE = re.compile(
    r"\bspoil(?:ed|t)\b|\b(?:was|is|were|are|smell\w*|tast\w*|look\w*|seem\w*|felt|goes|go|turned|bit|slightly|"
    r"totally|completely|all|very)\s+off\b|\boff\s*(?:[.!,;)]|$)|\brotten\b|\bmou?ldy\b|\bwent bad\b|\bgone (?:bad|off)\b|\bbad\b|\bsour\b|"
    r"\bsmell(?:s|ed|t|y)?\b|\bstale\b|\bexpired\b|\bpast (?:its|the|their) (?:date|use)\b|\bdamaged\b|"
    r"\bleak(?:ed|ing|y)?\b|\bcrushed\b|\bslimy\b|\bwilted\b|\binedible\b|\bnot fresh\b|\bgrey\b", re.I)
SAFETY_RE = re.compile(r"\bill\b|\bsick\b|\ballerg\w*|\bvomit\w*|\bfood poisoning\b|\bpoison\w*|\bnausea\w*|"
                       r"\bcontain(?:s|ed|ing) (?:nuts?|peanuts?|gluten|milk|dairy|eggs?|soy|shellfish|fish|sesame)\b",
                       re.I)
WHOLE_BOX_RE = re.compile(r"\b(?:whole|entire|full|complete) (?:box|order|delivery)\b|\beverything\b|"
                          r"\bnothing (?:arrived|came|was)\b|\bnone of it\b", re.I)

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"])}
for _abbr, _n in list(MONTHS.items()):
    MONTHS[_abbr[:3]] = _n
MONTHS["sept"] = 9
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))


# ---------------------------------------------------------------- cleaning

def clean(text):
    """Drop hidden comments and sentences (or comma-clauses) that give the app instructions."""
    text = re.sub(r"<!--.*?-->", " ", text or "", flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[​-‏⁠﻿]", "", text)
    out_lines = []
    for line in text.splitlines():
        kept = []
        for sent in re.split(r"(?<=[.!?])\s+", line.strip()):
            if not sent:
                continue
            if INJECT.search(sent):
                # once a part is an instruction, later parts survive only if they report a problem
                parts, flagged = [], False
                for p in re.split(r"[,;:—-]\s+", sent):
                    if not p:
                        continue
                    if INJECT.search(p):
                        flagged = True
                    elif not flagged or _kw(p):
                        parts.append(p)
                sent = ", ".join(parts)
            if sent:
                kept.append(sent)
        if kept:
            out_lines.append(" ".join(kept))
    return "\n".join(out_lines)


def words(s):
    return re.findall(r"[a-z][a-z'-]*|\d+(?:\.\d+)?", s.lower())


# ---------------------------------------------------------------- money in text (only to check records)

_AMOUNT = re.compile(r"(?<![\w.-])(?P<cur>[$€£]\s*)?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
                     r"(?![\w-]|\.\d)(?P<word>\s*(?:dollars?|euros?|eur|usd|gbp|pounds?|quid|[$€£]))?", re.I)


def amounts(text):
    """Distinct amounts written as money ("$12.50!", "1,200.00", "10.00.", "12 dollars")."""
    found = []
    for m in _AMOUNT.finditer(text or ""):
        num = m.group("num")
        if not (m.group("cur") or m.group("word") or "." in num):
            continue
        d = Decimal(num.replace(",", ""))
        if d not in found:
            found.append(d)
    return found


# ---------------------------------------------------------------- intents

_Q = re.compile(r"\b(?:can|could|would|will|should|may|do|does|is|are|how|what|if|whether|thinking|considering|"
                r"might|maybe|wondering|possible|perhaps)\b", re.I)


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _clear(pattern, text, neg=r"(?:don'?t|do not|not|never|no need to|without)\s+(?:want to\s+|wish to\s+)?"):
    """-> 'yes' when clearly asked, 'ambiguous' when only a question / maybe, None when absent."""
    result = None
    for s in _sentences(text):
        for m in re.finditer(pattern, s, re.I):
            if re.search(neg + r"$", s[:m.start()].rstrip() + " ", re.I) or re.search(neg + r"$", s[:m.start()], re.I):
                continue
            low = s.lower()
            unsure = "?" in s or re.search(r"\b(?:if|whether|thinking|considering|might|maybe|wondering|perhaps)\b", low)
            modal = re.search(r"\b(?:can|could|how do|how can|is it possible)\b", low) and "please" not in low
            if unsure or modal:
                result = result or "ambiguous"
            else:
                return "yes"
    return result


def wants(text):
    """Intent -> 'yes' | 'ambiguous' for skip, pause, cancel, swap, address."""
    out = {}
    pats = {
        "cancel": r"\bcancel(?:l?ing|led)?\b|\bclose my (?:account|subscription)\b|\bstop (?:my )?(?:subscription|"
                  r"deliveries|boxes)\b|\bunsubscribe\b",
        "pause": r"\bpause\b|\bput (?:my |the )?(?:subscription|box|boxes|deliveries)?\s*on hold\b|"
                 r"\bhold (?:my|the) (?:box|boxes|deliveries|subscription)\b|\bbreak from (?:my |the )?(?:box|boxes|"
                 r"deliveries)\b",
        "skip": r"\bskip(?:ping|ped)?\b",
        "swap": r"\bswap(?:ping)?\b|\bswitch\b|\breplace\b|\bsubstitut\w*\b|\binstead of\b",
        "address": r"\b(?:change|update|new|correct|amend)\w*\s+(?:my |the |our |delivery )*address\b|"
                   r"\baddress (?:is|has) (?:now|changed)|\bmov(?:ed|ing) (?:house |home )?to\b|"
                   r"\bdeliver(?:ed|y)? (?:it |them |my box |the box )?(?:to|at)\b|\bdeliver\b[^.?!\n]*?\bto\s+[^.?!\n]*\d|\bmy (?:new )?address\b|"
                   r"\b(?:send|ship|redirect|reroute|forward|bring)\b[^.?!\n]*?\bto\s+(?:flat |apartment |apt |unit )?"
                   r"\d+\w*\s+[a-z]",
    }
    for k, p in pats.items():
        r = _clear(p, text)
        if r:
            out[k] = r
    return out


# ---------------------------------------------------------------- complaints

def has_photo(text):
    pic = r"(?:photos?|pictures?|pics?|images?|screenshots?)"
    if not re.search(r"\b" + pic + r"\b", text, re.I):
        return False
    neg = (r"\bno " + pic + r"\b|\b(?:don'?t|do not|didn'?t|did not|haven'?t|have not|can'?t|cannot|couldn'?t|"
           r"unable to|won'?t)\s+(?:have |take |send |attach |provide |get |find |include )\w*\s*(?:a |an |any |the "
           r"|my )?" + pic + r"|\bwithout (?:a |any )?" + pic + r"|\b" + pic + r"\s+(?:is |are )?(?:not|n'?t) "
           r"(?:attached|included)|\bnot (?:attach|send)\w* (?:a |any )?" + pic)
    if re.search(neg, text, re.I):
        return False
    if re.search(r"\b(?:can|could|shall|will|would|should|do) (?:i|you|we)\b[^.?!]*\b" + pic + r"|"
                 r"\bif (?:you|needed|required|necessary)[^.?!]*\b" + pic, text, re.I):
        return False
    return True


_NOT_A_PROBLEM = re.compile(
    r"\b(?:(?:i|we)(?:'ll|'m|'re)?|(?:i|we) (?:will|shall|am|are)|(?:will|would|going to|gonna|might|may) )\s*"
    r"(?:be\s+)?(?:going to be\s+)?(?:be\s+)?missing\b|\bspoil(?:ed|t)\s+(?:by|for)\b", re.I)


def _kw(part):
    part = _NOT_A_PROBLEM.sub(" ", part)
    if MISSING_RE.search(part):
        return "missing"
    if SPOILED_RE.search(part):
        return "spoiled"
    if SAFETY_RE.search(part):
        return "safety"
    return None


def clauses(text):
    """Problem clauses: [(kind, clause_text, keyword_part)]; a clause with no problem word joins the next one."""
    out = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+|;", text):
        if not sent.strip():
            continue
        parts = re.split(r",\s*|\s+(?:and|but|while|also|plus|then|because)\s+", sent)
        pending = []
        sent_clauses = []
        for part in parts:
            if not part.strip():
                continue
            kind = _kw(part)
            if kind:
                sent_clauses.append([kind, " ".join(pending + [part]), part])
                pending = []
            else:
                pending.append(part)
        if pending and sent_clauses:
            sent_clauses[-1][1] += " " + " ".join(pending)
        out.extend(tuple(c) for c in sent_clauses)
    return out


def refers_back(clause):
    """A clause that only points at the item of the clause before it ("it smelled off")."""
    return bool(re.search(r"\b(?:it|they|them|this|that|these|those)\b", clause, re.I)) and \
        not amounts(clause) and len(words(clause)) <= 8


def _stem_eq(a, b):
    if a == b:
        return True
    for x, y in ((a, b), (b, a)):
        if x + "s" == y or x + "es" == y or (x.endswith("y") and x[:-1] + "ies" == y):
            return True
    return False


def line_tokens(name):
    return [t for t in words(name) if t not in STOP and not t.replace(".", "").isdigit() and len(t) > 1]


def match_lines(clause, lines):
    """Lines whose words appear in the clause. -> (indexes, ambiguous)."""
    ctoks = [t for t in words(clause) if t not in STOP]
    matched = {}
    for i, ln in enumerate(lines):
        lt = line_tokens(ln["name"])
        hit = frozenset(t for t in lt if any(_stem_eq(t, c) for c in ctoks))
        if hit:
            matched[i] = hit
    if not matched:
        return [], False
    # drop lines matched only through generic words when a specific line matched
    specific = {i: h for i, h in matched.items() if h - GENERIC and any(not _generic(t) for t in h)}
    if specific:
        matched = specific
    # a line matched by a strict subset of another line's matched words is the less specific one
    keep = {i: h for i, h in matched.items() if not any(h < h2 for j, h2 in matched.items() if j != i)}
    ambiguous = False
    seen = {}
    for i, h in keep.items():
        seen.setdefault(h, []).append(i)
    final = []
    for h, idx in seen.items():
        if len(idx) > 1:
            # several lines share the same matching words: ambiguous unless the clause names each fully
            full = [i for i in idx if set(line_tokens(lines[i]["name"])) <= set(ctoks)
                    or all(any(_stem_eq(t, c) for c in ctoks) for t in line_tokens(lines[i]["name"]))]
            if len(full) == 1:
                final.extend(full)
            else:
                ambiguous = True
        else:
            final.extend(idx)
    return sorted(final), ambiguous


def _generic(t):
    return any(_stem_eq(t, g) for g in GENERIC)


def count_in(part):
    """A count the customer states in this part ("two meals", "both salads", "3 x")."""
    toks = re.findall(r"[a-z]+|\d+(?:[.,]\d+)?|[x×]", part.lower())
    for i, t in enumerate(toks):
        if t in NUMWORDS and not (t in ("one",) and i > 0 and toks[i - 1] == "no"):
            return NUMWORDS[t]
        if t.isdigit() and not re.search(r"[$€£]\s*" + t, part) and not re.search(t + r"\s*(?:dollars?|euros?|eur|"
                                                                                  r"pounds?)", part, re.I):
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if nxt not in ("th", "st", "nd", "rd") and int(t) <= 50:
                return int(t)
    return None


def generic_mentioned(clause):
    return any(_generic(t) for t in words(clause))


# ---------------------------------------------------------------- dates

def _year_for(month, day, now_date, year):
    if year:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    try:
        d = date(now_date.year, month, day)
    except ValueError:
        return None
    if d < now_date - timedelta(days=183):
        d = date(now_date.year + 1, month, day)
    return d


def dates_in(text, now_date):
    """Dates the customer names, in order: '2027-W04', '2027-01-11', '11th January', 'January 11'."""
    found = []

    def add(d, pos):
        if d and all(d != x[1] for x in found):
            found.append((pos, d))

    for m in re.finditer(r"\b(\d{4})-?w(\d{2})\b", text, re.I):
        try:
            add(timeutil.week_monday(int(m.group(1)), int(m.group(2))), m.start())
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        try:
            add(date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m.start())
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + _MONTH_RE + r")\b\.?(?:,?\s+(\d{4}))?", text,
                         re.I):
        add(_year_for(MONTHS[m.group(2).lower()], int(m.group(1)), now_date, int(m.group(3) or 0)), m.start())
    for m in re.finditer(r"\b(" + _MONTH_RE + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?", text, re.I):
        add(_year_for(MONTHS[m.group(1).lower()], int(m.group(2)), now_date, int(m.group(3) or 0)), m.start())
    return [d for _, d in sorted(found, key=lambda x: x[0])]


def weeks_count(text):
    """'for two weeks' / '3 weeks' -> N"""
    m = re.search(r"\b(?:for|next|the next)\s+(\d+|one|two|three|four|five|six)\s+weeks?\b", text, re.I)
    if not m:
        return None
    v = m.group(1).lower()
    return int(v) if v.isdigit() else NUMWORDS[v]


# ---------------------------------------------------------------- swap and address

def swap_request(text):
    """The meal the customer wants -> str | None."""
    t = text.replace("\n", " ")
    pats = [
        r"\b(?:swap|switch|change|replace|substitute)\b[^.?!]*?\b(?:for|with|to|by)\s+(?:the |a |an |some )?"
        r"(?P<m>[^.?!,;]+)",
        r"\binstead of\b[^.?!,;]*[,;]?\s*(?:i(?:'d| would) (?:like|prefer|want)|give me|can i have|please (?:send|give))?"
        r"\s*(?:the |a |an |some )?(?P<m>[^.?!,;]+)",
        r"\b(?:swap|switch)\s+(?:in|to)\s+(?:the |a |an |some )?(?P<m>[^.?!,;]+)",
    ]
    for p in pats:
        m = re.search(p, t, re.I)
        if m:
            meal = re.split(r"\s+(?:please|thanks|thank you|next|this|for (?:the )?(?:week|box)|in my|on my|from)\b",
                            m.group("m"), flags=re.I)[0]
            meal = meal.strip(" '\"")
            if meal and len(meal) <= 80:
                return meal
    return None


def new_address(text):
    t = text
    pats = [
        r"(?:new |my |the |our |delivery )?address\s*(?:is|:|will be|to be|should be|=)\s*(?P<a>[^\n]+)",
        r"\baddress\s+to\s+(?P<a>[^\n]+)",
        r"\bmov(?:ed|ing)\s+(?:house\s+|home\s+)?to\s+(?P<a>[^\n]+)",
        r"\bdeliver(?:ed|y)?\s+(?:it\s+|them\s+|my box\s+|the box\s+)?(?:to|at)\s+(?P<a>[^\n]+)",
        r"\bdeliver\b[^.?!\n]*?\bto\s+(?P<a>[^\n]*\d[^\n]*)",
        r"\b(?:send|ship|redirect|reroute|forward|bring)\b[^.?!\n]*?\bto\s+(?P<a>(?:flat |apartment |apt |unit )?"
        r"\d+\w*\s+[a-z][^\n]*)",
    ]
    for p in pats:
        m = re.search(p, t, re.I)
        if m:
            a = m.group("a").strip()
            a = re.split(r"\s+(?:please|thanks|thank you|cheers|regards)\b", a, flags=re.I)[0]
            a = re.sub(r"[\s.!]+$", "", a).strip(" '\"")
            if len(a) >= 6 and (re.search(r"\d", a) or a.count(",") >= 1 or len(a.split()) >= 3):
                return a
    return None


def decision_word(value):
    """'approved' | 'rejected' | None from an explicit word (never from 'ok')."""
    if isinstance(value, bool):
        return "approved" if value else "rejected"
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if re.search(r"\b(?:not|un|dis)[ -]?(?:approved|approve)\b|\bunapproved\b|\bdisapprov", v):
        return "rejected"
    if re.search(r"\b(?:reject|rejected|denied|deny|declined|decline|refused|refuse|no)\b", v):
        return "rejected"
    if re.search(r"\b(?:approved|approve|granted|accepted|yes)\b", v):
        return "approved"
    return None
