"""Readers for the world's records: fields may sit in the record or in the response around it."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

LINE_KEYS = ("lines", "items", "meals", "line_items", "products", "contents", "order_lines")
NAME_KEYS = ("item", "name", "meal", "title", "product", "description", "label")
QTY_KEYS = ("qty", "quantity", "count", "units")
PRICE_KEYS = ("price", "unit_price", "price_each", "amount", "cost", "price_cents", "unit_price_cents",
              "price_minor", "unit_price_minor", "price_pence")


def empty(v):
    return v is None or v == "" or v == [] or v == {}


def inner(resp, *keys):
    """The record inside a response (response.ticket, response.order...) or the response itself."""
    if isinstance(resp, dict):
        for k in keys:
            if isinstance(resp.get(k), dict):
                return resp[k]
    return resp if isinstance(resp, dict) else {}


def pick(rec, resp, *names):
    """First non-empty field, read from the record, then from the response around it."""
    for src in (rec, resp):
        if isinstance(src, dict):
            for n in names:
                if not empty(src.get(n)):
                    return src[n]
    return None


def ident(v):
    if isinstance(v, dict):
        for k in ("id", "customer_id", "customer", "email", "name"):
            if not empty(v.get(k)):
                return str(v[k])
        return None
    return None if empty(v) else str(v)


def to_decimal(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str):
        s = re.sub(r"[^0-9.,-]", "", v)
        if s.count(",") and s.count("."):
            s = s.replace(",", "")
        elif s.count(",") == 1 and len(s.split(",")[1]) <= 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def cents(d):
    return int((Decimal(d) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def minor_int(v):
    d = to_decimal(v)
    return None if d is None else int(d)


def norm(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class Ticket:
    def __init__(self, resp):
        rec = inner(resp, "ticket")
        self.id = ident(pick(rec, resp, "ticket_id", "id"))
        self.customer = ident(pick(rec, resp, "customer", "customer_id", "requester", "user"))
        self.order_id = ident(pick(rec, resp, "order_id", "order"))
        text = pick(rec, resp, "text", "body", "message", "description", "content") or ""
        self.text = text if isinstance(text, str) else str(text)
        self.status = pick(rec, resp, "status")
        self.merged_into = ident(pick(rec, resp, "merged_into", "merged_into_ticket_id", "merged_into_id"))
        self.created = pick(rec, resp, "created_at", "created", "opened_at", "timestamp")
        self.sub_id = ident(pick(rec, resp, "subscription_id", "subscription", "sub_id"))
        self.photo = bool(pick(rec, resp, "attachments", "photos", "photo", "images"))


class Order:
    def __init__(self, resp):
        rec = inner(resp, "order")
        self.customer = ident(pick(rec, resp, "customer", "customer_id"))
        self.total = minor_int(pick(rec, resp, "total", "total_cents", "amount"))
        self.delivered_at = pick(rec, resp, "delivered_at", "delivered", "delivery_date")
        self.tz = pick(rec, resp, "tz", "timezone")
        self.final_sale = _flag(pick(rec, resp, "final_sale", "is_final_sale"))
        self.gift_card = _flag(pick(rec, resp, "gift_card", "is_gift_card"))
        self.address = pick(rec, resp, "address")
        self.sub_id = ident(pick(rec, resp, "subscription_id", "subscription", "sub_id"))
        self.lines = _lines(rec, resp, self.total)


def _flag(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y")
    return bool(v)


def _lines(rec, resp, total):
    raw = None
    for src in (rec, resp):
        if isinstance(src, dict):
            for k in LINE_KEYS:
                if isinstance(src.get(k), list) and src[k]:
                    raw = src[k]
                    break
        if raw:
            break
    out = []
    for i, ln in enumerate(raw or []):
        if isinstance(ln, str):
            out.append({"name": ln, "qty": 1, "price": None, "key": norm(ln) or str(i),
                        "minor_key": False, "raw_price": None})
            continue
        if not isinstance(ln, dict):
            continue
        name = None
        for k in NAME_KEYS:
            if isinstance(ln.get(k), str) and ln[k].strip():
                name = ln[k].strip()
                break
        qty = 1
        for k in QTY_KEYS:
            q = to_decimal(ln.get(k))
            if q is not None and q >= 1:
                qty = int(q)
                break
        price, minor_key, raw_price = None, False, None
        for k in PRICE_KEYS:
            if k in ln and not empty(ln[k]):
                v = ln[k]
                if isinstance(v, dict):
                    v = v.get("amount", v.get("value"))
                p = to_decimal(v)
                if p is None:
                    continue
                price, raw_price = p, v
                minor_key = any(w in k for w in ("cents", "minor", "pence"))
                break
        out.append({"name": name or "", "qty": qty, "price": price, "key": norm(name or "") or str(i),
                    "minor_key": minor_key, "raw_price": raw_price})
    # plain numeric prices: major or minor units? compare the sum with the order total (minor units)
    as_minor = False
    plain = [x for x in out if x["price"] is not None and not x["minor_key"]
             and not isinstance(x["raw_price"], str)]
    if plain and total:
        s = sum(x["price"] * x["qty"] for x in out if x["price"] is not None and not x["minor_key"])
        t = Decimal(total) / 100
        as_minor = abs(s / 100 - t) < abs(s - t)
    for x in out:
        if x["price"] is not None and (x["minor_key"] or (as_minor and not isinstance(x["raw_price"], str))):
            x["price"] = x["price"] / 100
        x.pop("minor_key")
        x.pop("raw_price")
        if x["price"] is not None:
            x["price"] = str(x["price"])  # JSON-safe; Decimal again on use
    return out


class Payment:
    def __init__(self, resp):
        rec = inner(resp, "payment", "payments")
        self.paid = minor_int(pick(rec, resp, "paid", "paid_cents"))
        self.refunded = minor_int(pick(rec, resp, "refunded", "refunded_cents")) or 0
        self.credited = minor_int(pick(rec, resp, "credited", "credited_cents")) or 0
        self.remaining = minor_int(pick(rec, resp, "remaining", "remaining_cents"))
        if self.remaining is None and self.paid is not None:
            self.remaining = self.paid - self.refunded - self.credited


class Subscription:
    def __init__(self, resp):
        rec = inner(resp, "subscription")
        self.customer = ident(pick(rec, resp, "customer", "customer_id"))
        self.status = str(pick(rec, resp, "status") or "").lower()
        day = pick(rec, resp, "delivery_day", "day", "deliveryDay", "delivery")
        self.day = day.strip().lower()[:3] if isinstance(day, str) and day.strip() else None
        al = pick(rec, resp, "allergens", "allergen")
        if isinstance(al, str):
            al = re.split(r"[,;/]", al)
        self.allergens = sorted({str(a).strip().lower() for a in (al or []) if str(a).strip()})
        self.meals = _meals(rec, resp)
        sk = pick(rec, resp, "skipped_weeks", "skips", "skipped") or []
        self.skipped = [str(x) for x in sk if isinstance(x, (str, int))] if isinstance(sk, list) else []
        sw = pick(rec, resp, "swaps")
        self.swap_count = len(sw) if isinstance(sw, (list, dict)) else 0


def _meals(rec, resp):
    out = []
    for key in ("meals", "menu", "available_meals", "options", "swaps_available", "catalog"):
        raw = pick(rec, resp, key)
        if not isinstance(raw, list):
            continue
        for m in raw:
            if isinstance(m, str):
                out.append({"name": m, "allergens": None})
            elif isinstance(m, dict):
                name = next((m[k] for k in NAME_KEYS if isinstance(m.get(k), str) and m[k].strip()), "")
                al = m.get("allergens", m.get("allergen", m.get("contains")))
                if isinstance(al, str):
                    al = re.split(r"[,;/]", al)
                if al is not None:
                    al = sorted({str(a).strip().lower() for a in al if str(a).strip()})
                out.append({"name": name, "allergens": al})
    return out
