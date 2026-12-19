"""Reading the client's records under whatever field names they use."""
from decimal import Decimal, ROUND_HALF_UP

from .parse import tokens, GENERIC
from .worldio import pick, empty

LINE_KEYS = ("lines", "items", "meals", "line_items", "contents", "products")
NAME_KEYS = ("item", "name", "meal", "title", "product", "description", "label")
MINOR_KEYS = ("price_minor", "price_cents", "unit_price_minor", "unit_price_cents", "amount_minor",
              "amount_cents", "cents", "minor", "unit_minor")
MAJOR_KEYS = ("price", "unit_price", "amount", "cost", "unit_cost", "value")


def money_dec(v):
    """Decimal from a number or a string like '12.50' / '€12,50' (None if not a number)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, dict):
        for k in ("minor", "cents", "amount", "value"):
            if k in v:
                return money_dec(v[k])
        return None
    s = str(v).strip().replace("€", "").replace("$", "").replace("£", "").replace(" ", "")
    if "," in s and "." not in s and len(s.split(",")[-1]) <= 2:
        s = s.replace(",", ".")
    s = s.replace(",", "")
    try:
        return Decimal(s)
    except Exception:  # noqa: BLE001
        return None


def cents(d):
    return int(Decimal(d).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def minor_of(v, minor_default=True):
    """Integer minor units from a field that is minor units (`minor_default`) or major units."""
    d = money_dec(v)
    if d is None:
        return None
    return cents(d if minor_default else d * 100)


def get_lines(order_rec, outer):
    raw = None
    for src in (order_rec, outer):
        if isinstance(src, dict):
            for k in LINE_KEYS:
                if isinstance(src.get(k), (list, dict)) and src.get(k):
                    raw = src[k]
                    break
        if raw:
            break
    if isinstance(raw, dict):
        raw = [{"name": k, **(v if isinstance(v, dict) else {"qty": v})} for k, v in raw.items()]
    lines = []
    for r in raw or []:
        if isinstance(r, str):
            r = {"name": r}
        if not isinstance(r, dict):
            continue
        name = next((str(r[k]) for k in NAME_KEYS if not empty(r.get(k)) and not isinstance(r.get(k), (dict, list))), None)
        if not name:
            continue
        try:
            qty = int(Decimal(str(r.get("qty", r.get("quantity", 1)) or 1)))
        except Exception:  # noqa: BLE001
            qty = 1
        minor_raw = next((r[k] for k in MINOR_KEYS if not empty(r.get(k))), None)
        major_raw = next((r[k] for k in MAJOR_KEYS if not empty(r.get(k))), None)
        lines.append({"name": name, "qty": max(1, qty), "minor_raw": minor_raw, "major_raw": major_raw,
                      "tokens": tokens(name)})
    return lines


def price_lines(lines, total_minor):
    """Fill line['unit'] (integer minor units, or None). A plain `price` may be major or minor units:
    choose the reading that adds up to the order total, else strings/decimals are major, integers minor."""
    for ln in lines:
        ln["unit"] = None
        if ln["minor_raw"] is not None:
            ln["unit"] = minor_of(ln["minor_raw"], True)
    todo = [ln for ln in lines if ln["unit"] is None and ln["major_raw"] is not None]
    if not todo:
        return lines

    def as_major(ln):
        return minor_of(ln["major_raw"], False)

    def as_minor(ln):
        return minor_of(ln["major_raw"], True)

    mode = None
    if total_minor:
        for name, fn in (("major", as_major), ("minor", as_minor)):
            s = sum((ln["unit"] if ln["unit"] is not None else fn(ln)) * ln["qty"]
                    for ln in lines if (ln["unit"] is not None or ln["major_raw"] is not None))
            if s == total_minor:
                mode = name
                break
    for ln in todo:
        if mode is None:
            raw = ln["major_raw"]
            is_int = isinstance(raw, int) or (isinstance(raw, str) and raw.strip().isdigit())
            m = "minor" if is_int else "major"
        else:
            m = mode
        ln["unit"] = as_minor(ln) if m == "minor" else as_major(ln)
    return lines


def match_line(clause, lines):
    """Best line for the customer's words: (line, 'ok') | (None, 'none') | (None, 'ambiguous')."""
    ct = set(tokens(clause))
    scored = []
    for ln in lines:
        ov = [t for t in ln["tokens"] if t in ct]
        if ov:
            specific = [t for t in ov if t not in GENERIC]
            scored.append((len(specific), len(ov), ln))
    if not scored:
        return None, "none"
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top = [s for s in scored if (s[0], s[1]) == (scored[0][0], scored[0][1])]
    if len(top) > 1:
        exact = [s for s in top if set(s[2]["tokens"]) == ct & set(s[2]["tokens"]) and len(s[2]["tokens"]) == len(set(ct) & set(s[2]["tokens"]))]
        gen_exact = [s for s in exact if all(t in GENERIC for t in s[2]["tokens"])]
        if scored[0][0] == 0 and len(gen_exact) == 1:
            return gen_exact[0][2], "ok"
        if len(exact) == 1:
            return exact[0][2], "ok"
        names = {s[2]["name"].lower() for s in top}
        if len(names) == 1:
            return top[0][2], "ok"
        return None, "ambiguous"
    return scored[0][2], "ok"
