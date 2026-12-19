"""A small fake world and store, built from the sample records in SPEC.md."""
import threading


def env(tool, response, status="ok"):
    return {"ok": True, "data": {"status": status, "replayed": False, "response": response, "tool": tool},
            "error": None, "grade": None}


def err(tool, name):
    return env(tool, {"error": name}, "error")


class FakeStore:
    def __init__(self):
        self.d = {}
        self.locks = {}
        self.guard = threading.RLock()

    def get(self, ns, key, default=None):
        return self.d.get((ns, key), default)

    def put(self, ns, key, value):
        self.d[(ns, key)] = value

    def put_if_absent(self, ns, key, value):
        if (ns, key) in self.d:
            return False, self.d[(ns, key)]
        self.d[(ns, key)] = value
        return True, value

    def named_lock(self, name):
        with self.guard:
            return self.locks.setdefault(name, threading.RLock())

    def lock(self):
        raise AssertionError("the app must never take store.lock()")


class FakeWorld:
    WRITES = {"helpdesk_merge", "helpdesk_reply", "helpdesk_set_status", "kitchen_file_packing_report",
              "orders_update_address", "payments_issue_credit", "payments_refund", "subscription_cancel",
              "subscription_pause", "subscription_skip", "subscription_swap", "teamchat_post",
              "teamchat_request_approval"}

    def __init__(self):
        self.tickets, self.orders, self.subs, self.pay, self.approvals = {}, {}, {}, {}, {}
        self.search = {}
        self.calls, self.writes, self.keys = [], [], {}
        self.fail_before = {}   # tool -> list of exception messages raised before applying
        self.fail_after = {}    # tool -> list of exception messages raised after applying
        self.brownout = {}      # tool -> number of calls answered with a 503 envelope before it works again
        self.refuse = {}        # tool -> business error name
        self.merged = {}
        self.replies = {}

    # --- seeding
    def add_order(self, oid, customer="cust-1", lines=None, total=None, delivered_at="2026-12-18 10:00", **kw):
        lines = lines if lines is not None else [
            {"name": "fish pie", "qty": 2, "price": "12.50"}, {"item": "bread", "qty": 1, "price": 3.5},
            {"meal": "yoghurt", "qty": 1, "price": "2.00"}]
        self.orders[oid] = dict({"customer": customer, "total": total or 3050, "delivered_at": delivered_at,
                                 "tz": "Europe/Dublin", "final_sale": False, "gift_card": False,
                                 "address": "1 Old Road", "lines": lines}, **kw)
        self.pay[oid] = {"paid": total or 3050, "refunded": 0, "credited": 0, "remaining": total or 3050}

    def add_ticket(self, tid, text, customer="cust-1", order="o-1", **kw):
        self.tickets[tid] = dict({"id": tid, "customer": customer, "order_id": order, "text": text,
                                  "status": "open", "replies": 0, "merged_into": None}, **kw)

    def add_sub(self, sid="cust-1", day="tue", allergens=(), meals=None, customer="cust-1", **kw):
        self.subs[sid] = dict({"customer": customer, "status": "active", "delivery_day": day,
                               "allergens": list(allergens), "meals": meals or ["fish pie", "lentil soup"]}, **kw)

    # --- helpers for assertions
    def written(self, tool):
        return [a for t, a in self.writes if t == tool]

    # --- the world
    def call(self, tool, args):
        self.calls.append((tool, dict(args)))
        if self.fail_before.get(tool):
            raise RuntimeError(self.fail_before[tool].pop(0))
        if self.brownout.get(tool):
            self.brownout[tool] -= 1
            return {"ok": False, "data": None, "error": "503 temporarily unavailable", "grade": None}
        if tool in self.refuse:
            return err(tool, self.refuse[tool])
        key = args.get("idempotency_key")
        if tool in self.WRITES and key in self.keys:
            r = dict(self.keys[key])
            r["data"] = dict(r["data"], replayed=True)
            return r
        res = getattr(self, "t_" + tool)(args)
        if tool in self.WRITES and res["data"]["status"] == "ok":
            self.writes.append((tool, dict(args)))
            if key:
                self.keys[key] = res
        if self.fail_after.get(tool):
            raise RuntimeError(self.fail_after[tool].pop(0))
        return res

    def t_helpdesk_get_ticket(self, a):
        t = self.tickets.get(a["ticket_id"])
        return env("helpdesk_get_ticket", {"ticket": dict(t)} if t else {"error": "ticket_unknown"},
                   "ok" if t else "error")

    def t_helpdesk_search(self, a):
        q = a["query"]
        ids = [i for i, t in self.tickets.items() if q in (t["order_id"], t["customer"])]
        return env("helpdesk_search", {"ticket_ids": ids})

    def t_helpdesk_merge(self, a):
        self.tickets[a["ticket_id"]]["merged_into"] = a["into_ticket_id"]
        return env("helpdesk_merge", {"merged": True})

    def t_helpdesk_reply(self, a):
        if self.tickets[a["ticket_id"]]["merged_into"]:
            return err("helpdesk_reply", "ticket_merged")
        self.replies.setdefault(a["ticket_id"], []).append(a["text"])
        return env("helpdesk_reply", {"ok": True})

    def t_helpdesk_set_status(self, a):
        self.tickets[a["ticket_id"]]["status"] = a["status"]
        return env("helpdesk_set_status", {"ok": True})

    def t_orders_get(self, a):
        o = self.orders.get(a["order_id"])
        return env("orders_get", {"order": dict(o)} if o else {"error": "order_unknown"}, "ok" if o else "error")

    def t_orders_search(self, a):
        return env("orders_search", {"order_ids": [i for i, o in self.orders.items() if o["customer"] == a["customer"]]})

    def t_orders_get_subscription(self, a):
        s = self.subs.get(a["subscription_id"])
        if s is None and getattr(self, "raise_404", False):
            raise RuntimeError("404 not found: orders_get_subscription %s" % a)
        return env("orders_get_subscription", {"subscription": dict(s)} if s else {"error": "subscription_unknown"},
                   "ok" if s else "error")

    def t_orders_update_address(self, a):
        self.orders[a["order_id"]]["address"] = a["address"]
        return env("orders_update_address", {"ok": True})

    def t_payments_get(self, a):
        p = self.pay.get(a["order_id"])
        return env("payments_get", dict(p) if p else {"error": "order_unknown"}, "ok" if p else "error")

    def _pay(self, tool, a, field):
        p = self.pay[a["order_id"]]
        if a["amount"] > p["remaining"]:
            return err(tool, "exceeds_remaining")
        p[field] += a["amount"]
        p["remaining"] -= a["amount"]
        return env(tool, {"ok": True})

    def t_payments_refund(self, a):
        return self._pay("payments_refund", a, "refunded")

    def t_payments_issue_credit(self, a):
        return self._pay("payments_issue_credit", a, "credited")

    def t_subscription_skip(self, a):
        self.subs[a["subscription_id"]].setdefault("skipped_weeks", []).append(a["week"])
        return env("subscription_skip", {"ok": True})

    def t_subscription_pause(self, a):
        self.subs[a["subscription_id"]]["status"] = "paused"
        return env("subscription_pause", {"ok": True})

    def t_subscription_cancel(self, a):
        self.subs[a["subscription_id"]]["status"] = "cancelled"
        return env("subscription_cancel", {"ok": True})

    def t_subscription_swap(self, a):
        return env("subscription_swap", {"ok": True})

    def t_teamchat_request_approval(self, a):
        aid = "appr-%d" % (len(self.approvals) + 1)
        self.approvals[aid] = dict(a, status="pending")
        return env("teamchat_request_approval", {"approval_id": aid})

    def t_teamchat_get_approval(self, a):
        x = self.approvals.get(a["approval_id"])
        return env("teamchat_get_approval", dict(x) if x else {"error": "approval_unknown"}, "ok" if x else "error")

    def t_kitchen_file_packing_report(self, a):
        return env("kitchen_file_packing_report", {"filed": True})
