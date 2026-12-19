"""Calling the world's tools and unwrapping its answers."""
import json

OUTAGE_WORDS = ("503", "temporarily", "timeout", "timed out", "gave up after")
NOT_FOUND_WORDS = ("unknown", "not_found", "not found", "no_such", "does not exist", "missing_")


class Outage(Exception):
    """A temporary failure: propagate so the harness re-sends the delivery."""


def outage_text(msg):
    m = str(msg or "").lower()
    return any(w in m for w in OUTAGE_WORDS)


class Answer:
    def __init__(self, ok, data, error=None):
        self.ok = ok
        self.data = data if isinstance(data, dict) else {"value": data}
        self.error = error or ""

    @property
    def not_found(self):
        e = self.error.lower()
        return (not self.ok) and any(w in e for w in NOT_FOUND_WORDS)


def _err_text(err):
    """(present, message, code0) for an error value of any shape."""
    if err is None or err is False:
        return False, "", False
    if isinstance(err, dict):
        msg = err.get("message") or err.get("error") or err.get("detail") or ""
        return True, str(msg), err.get("code") == 0
    return True, str(err), False


def unwrap(raw):
    r = raw
    if isinstance(r, str):
        try:
            r = json.loads(r)
        except ValueError:
            return Answer(True, {"value": r})
    if not isinstance(r, dict):
        return Answer(True, {"value": r})
    d = r
    outer_ok = r.get("ok")
    if isinstance(r.get("data"), dict):
        d = r["data"]
    status = d.get("status") if isinstance(d.get("status"), str) else None
    resp = d.get("response") if "response" in d else None
    if resp is None:
        resp = {k: v for k, v in d.items() if k not in ("status", "tool", "replayed", "ok")}
    if isinstance(resp, str):
        resp = {"value": resp}
    if not isinstance(resp, dict):
        resp = {"value": resp}
    err_present, msg, code0 = False, "", False
    for cand in (resp.get("error"), d.get("error") if d is not resp else None, r.get("error")):
        if cand is None:
            continue
        p, m, c0 = _err_text(cand)
        if p and (m or c0 or status == "error" or outer_ok is False or cand != ""):
            err_present, msg, code0 = True, m, c0
            break
    if not err_present and (status == "error" or outer_ok is False):
        err_present, msg = True, ""
    if err_present:
        if outage_text(msg) or code0 or not msg.strip():
            raise Outage(f"world outage: {msg or 'empty error'}")
        return Answer(False, resp, msg)
    return Answer(True, resp)


class Client:
    def __init__(self, world):
        self.world = world

    def call(self, tool, args):
        try:
            raw = self.world.call(tool, args)
        except Outage:
            raise
        except Exception as e:  # noqa: BLE001 - classify by message
            if outage_text(e):
                raise
            return Answer(False, {}, str(e) or "refused")
        return unwrap(raw)


def empty(v):
    return v is None or v == "" or v == [] or v == {}


def pick(rec, outer, names, default=None):
    """First non-empty field `names` in the record, else in the response around it."""
    for src in (rec, outer):
        if isinstance(src, dict):
            for n in names:
                if not empty(src.get(n)):
                    return src[n]
    return default


def sub_record(resp, key):
    v = resp.get(key) if isinstance(resp, dict) else None
    return v if isinstance(v, dict) else resp
