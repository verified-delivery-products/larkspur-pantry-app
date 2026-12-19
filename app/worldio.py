"""Calling the client's tools and reading the answers (envelopes, business errors, outages)."""
import json

OUTAGE_WORDS = ("503", "temporarily", "timeout", "timed out", "gave up after", "unavailable", "brownout")


class Answer:
    def __init__(self, response, error=None):
        self.response = response
        self.error = error  # None, or a lower-case business error text

    @property
    def ok(self):
        return self.error is None

    @property
    def not_found(self):
        e = self.error or ""
        return "unknown" in e or "not_found" in e or "not found" in e or "no such" in e

    def get(self, *names, default=None):
        r = self.response
        if isinstance(r, dict):
            for n in names:
                if r.get(n) not in (None, "", [], {}):
                    return r[n]
        return default


class Outage(RuntimeError):
    pass


def _error_text(err):
    """-> (text, code)"""
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("message") or err.get("error") or err.get("detail") or ""
        return str(msg), code
    if err is None:
        return "", None
    return str(err), None


def _is_outage(text, code):
    t = (text or "").strip().lower()
    if not t:
        return True
    if code is not None and str(code) == "0":
        return True
    return any(w in t for w in OUTAGE_WORDS)


def _raise_outage(text, tool):
    raise Outage("503 temporarily unavailable (%s): %s" % (tool, text or "empty error"))


def unwrap(raw, tool=""):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return Answer({"text": raw})
    if not isinstance(raw, dict):
        return Answer(raw)
    if raw.get("ok") is False:
        text, code = _error_text(raw.get("error"))
        if _is_outage(text, code):
            _raise_outage(text, tool)
        return Answer({}, text.lower())
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    resp = data.get("response") if "response" in data else data
    status = str(data.get("status") or "").lower()
    err_val = None
    has_err = False
    if status == "error":
        has_err = True
        if isinstance(resp, dict) and "error" in resp:
            err_val = resp.get("error")
        else:
            err_val = data.get("error")
    elif isinstance(resp, dict) and "error" in resp and resp.get("error") not in (None, False):
        has_err = True
        err_val = resp.get("error")
    elif "error" in data and data.get("error") not in (None, False, ""):
        has_err = True
        err_val = data.get("error")
    if has_err:
        text, code = _error_text(err_val)
        if _is_outage(text, code):
            _raise_outage(text, tool)
        return Answer(resp if isinstance(resp, dict) else {}, text.lower())
    return Answer(resp)


def call(world, tool, args):
    """Call a tool. Exceptions from the world propagate (the harness re-sends); outages re-raise."""
    return unwrap(world.call(tool, args), tool)
