"""A small fake world and store, built from the shapes of SPEC.md's sample records."""
import threading


class FakeStore:
    def __init__(self):
        self.data = {}
        self._locks = {}
        self._mu = threading.Lock()

    def get(self, ns, key, default=None):
        import copy
        return copy.deepcopy(self.data.get((ns, key), default))

    def put(self, ns, key, value):
        import copy
        self.data[(ns, key)] = copy.deepcopy(value)

    def put_if_absent(self, ns, key, value):
        with self._mu:
            if (ns, key) in self.data:
                return False, self.data[(ns, key)]
            self.data[(ns, key)] = value
            return True, value

    def named_lock(self, name):
        with self._mu:
            return self._locks.setdefault(name, threading.RLock())

    def lock(self):  # the gate refuses an app that calls this
        raise AssertionError("store.lock() must never be used")


def env(status, response, tool):
    return {"ok": True, "data": {"status": status, "replayed": False, "response": response, "tool": tool},
            "error": None, "grade": None}


class FakeWorld:
    CHANNELS = {"#accounts", "#office-orders"}

    def __init__(self):
        self.tickets, self.orders, self.subs, self.payments = {}, {}, {}, {}
        self.calls = []          # every call (tool, args)
        self.effects = []        # writes that actually happened (after idempotency de-dupe)
        self.keys = {}
        self.faults = {}         # tool -> list of exceptions/answers to give first
        self.approvals = {}
        self.n = 0
        self.channels = set(self.CHANNELS)

    def effects_of(self, tool):
        return [a for t, a in self.effects if t == tool]

    def call(self, tool, args):
        self.calls.append((tool, dict(args)))
        if self.faults.get(tool):
            f = self.faults[tool].pop(0)
            if isinstance(f, Exception):
                raise f
            return f
        fn = getattr(self, "t_" + tool, None)
        if fn is None:
            return env("error", {"error": "tool_unknown"}, tool)
        key = args.get("idempotency_key")
        if key is not None and (tool, key) in self.keys:
            return self.keys[(tool, key)]
        status, resp = fn(args)
        out = env(status, resp, tool)
        if key is not None and status == "ok":
            self.keys[(tool, key)] = out
        return out

    def _write(self, tool, args):
        self.effects.append((tool, dict(args)))

    # reads
    def t_helpdesk_get_ticket(self, a):
        t = self.tickets.get(a["ticket_id"])
        if not t:
            return "error", {"error": "ticket_unknown"}
        t = dict(t)
        if t.pop("_outer_text", False):
            text = t.pop("text")
            return "ok", {"ticket": dict(t, text=""), "text": text}
        return "ok", {"ticket": t}

    def t_orders_get(self, a):
        o = self.orders.get(a["order_id"])
        return ("ok", {"order": o}) if o else ("error", {"error": "order_unknown"})

    def t_orders_search(self, a):
        return "ok", {"order_ids": [i for i, o in self.orders.items() if o.get("customer") == a["customer"]]}

    def t_orders_get_subscription(self, a):
        s = self.subs.get(a["subscription_id"])
        return ("ok", {"subscription": s}) if s else ("error", {"error": "subscription_unknown"})

    def t_payments_get(self, a):
        p = self.payments.get(a["order_id"])
        return ("ok", dict(p)) if p else ("error", {"error": "order_unknown"})

    def t_teamchat_get_approval(self, a):
        p = self.approvals.get(a["approval_id"])
        return ("ok", {"approval": p}) if p else ("error", {"error": "approval_unknown"})

    def t_kitchen_get_cutoffs(self, a):
        return "ok", {"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}, "tz": "Europe/Dublin"}

    # writes
    def t_helpdesk_reply(self, a):
        t = self.tickets.get(a["ticket_id"])
        if t and t.get("merged_into"):
            return "error", {"error": "ticket_merged"}
        self._write("helpdesk_reply", a)
        return "ok", {"sent": True}

    def t_helpdesk_merge(self, a):
        self.tickets[a["ticket_id"]]["merged_into"] = a["into_ticket_id"]
        self._write("helpdesk_merge", a)
        return "ok", {"merged": True}

    def t_helpdesk_set_status(self, a):
        self._write("helpdesk_set_status", a)
        return "ok", {}

    def t_teamchat_post(self, a):
        if a["channel"] not in self.channels:
            return "error", {"error": "channel_unknown"}
        self._write("teamchat_post", a)
        return "ok", {}

    def t_teamchat_request_approval(self, a):
        if a["channel"] not in self.channels:
            return "error", {"error": "channel_unknown"}
        self.n += 1
        aid = f"ap-{self.n}"
        self.approvals[aid] = {"id": aid, "status": "pending", "channel": a["channel"], "subject": a["subject"]}
        self._write("teamchat_request_approval", a)
        return "ok", {"approval_id": aid}

    def t_payments_refund(self, a):
        p = self.payments[a["order_id"]]
        if a["amount"] > p["remaining"]:
            return "error", {"error": "exceeds_remaining"}
        p["remaining"] -= a["amount"]
        self._write("payments_refund", a)
        self.n += 1
        return "ok", {"refund_id": f"rf-{self.n}"}

    def t_payments_issue_credit(self, a):
        self._write("payments_issue_credit", a)
        return "ok", {"credit_id": "cr"}

    def t_subscription_skip(self, a):
        self._write("subscription_skip", a)
        return "ok", {}

    def t_subscription_pause(self, a):
        self._write("subscription_pause", a)
        return "ok", {}

    def t_subscription_swap(self, a):
        self._write("subscription_swap", a)
        return "ok", {}

    def t_subscription_cancel(self, a):
        self._write("subscription_cancel", a)
        return "ok", {}

    def t_orders_update_address(self, a):
        self._write("orders_update_address", a)
        return "ok", {}

    def t_kitchen_file_packing_report(self, a):
        self._write("kitchen_file_packing_report", a)
        return "ok", {}
