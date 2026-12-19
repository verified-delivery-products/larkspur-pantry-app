"""One customer ticket: read the records once, decide what to do (a serialisable plan)."""
from datetime import timedelta
from decimal import Decimal
import re

from . import config, textparse, timeutil
from .worldio import OUTAGE_WORDS
from .records import Order, Subscription, Ticket, cents, norm
from .replies import money

_UNSET = object()


_SUB_RE = re.compile(r"\b(?:sub(?:scription)?[\s:#-]*(?:id)?[\s:#-]*)?(S-\d+)\b", re.I)


class Case:
    def __init__(self, app, ticket, payload, now, rules=None):
        self.rules = rules or config.RULES_NEW
        self.app = app
        self.t = ticket
        self.payload = payload
        self.now = now or timeutil.parse_dt(ticket.created)
        self._order = _UNSET
        self._sub = _UNSET
        self._order_id = _UNSET
        self._sub_id_used = None
        self.text = ""

    # ------------------------------------------------------------------ records (each read once)
    def order_id(self):
        if self._order_id is _UNSET:
            oid = self.t.order_id
            if not oid and self.t.customer:
                ans = self.app.w("orders_search", {"customer": self.t.customer})
                ids = ans.get("order_ids", "orders", "ids") if ans.ok else None
                if ids is None and ans.ok and isinstance(ans.response, list):
                    ids = ans.response
                ids = [str(i.get("id") if isinstance(i, dict) else i) for i in (ids or [])]
                if len(ids) == 1:
                    oid = ids[0]
                else:
                    named = [i for i in ids if i.lower() in self.text.lower()]
                    oid = named[0] if len(named) == 1 else None
            self._order_id = oid
        return self._order_id

    def order(self):
        if self._order is _UNSET:
            self._order = None
            oid = self.order_id()
            if oid:
                ans = self.app.w("orders_get", {"order_id": oid})
                if ans.ok:
                    self._order = Order(ans.response)
        return self._order

    def sub_id(self):
        sid = self.t.sub_id or (self.payload.get("subscription_id") and str(self.payload["subscription_id"]))
        if not sid:
            m = _SUB_RE.search(self.t.text or "")
            sid = m.group(1) if m else None
        if not sid:
            order = self.order() if self.order_id() else None
            sid = order.sub_id if order else None
        return sid

    def sub(self):
        if self._sub is _UNSET:
            self._sub = None
            tried = []
            for sid in (self.sub_id(), self.t.customer):
                if not sid or sid in tried:
                    continue
                tried.append(sid)
                try:
                    ans = self.app.w("orders_get_subscription", {"subscription_id": sid})
                except Exception as e:  # a plain "not found" is an answer, an outage is not
                    msg = str(e).lower()
                    if any(w in msg for w in OUTAGE_WORDS) or not ("404" in msg or "not found" in msg):
                        raise
                    continue
                if ans.ok:
                    sub = Subscription(ans.response)
                    if sub.customer and self.t.customer and sub.customer != self.t.customer:
                        continue
                    self._sub = sub
                    self._sub_id_used = sid
                    self._register(sid)
                    break
        return self._sub

    def _register(self, sid):
        with self.app.lock("registry:subs"):
            ids = list(self.app.store.get("subs", "ids") or [])
            if sid not in ids:
                ids.append(sid)
                self.app.store.put("subs", "ids", ids)

    # ------------------------------------------------------------------ duplicates (R6)
    def find_first_duplicate(self):
        t = self.t
        oid = t.order_id
        if not oid or not t.customer:
            return None
        ans = self.app.w("helpdesk_search", {"query": oid})
        if not ans.ok:
            return None
        ids = ans.get("ticket_ids", "tickets", "ids")
        if ids is None and isinstance(ans.response, list):
            ids = ans.response
        ids = [str(i.get("id") if isinstance(i, dict) else i) for i in (ids or [])]
        mine = self._signature(textparse.clean(t.text))
        if not mine[0] or not ids:
            return None
        before = ids[:ids.index(t.id)] if t.id in ids else ids
        mine_created = timeutil.parse_dt(t.created)
        for cid in [i for i in ids if i != t.id][:config.MAX_DUPLICATE_CANDIDATES]:
            other = self.app.w("helpdesk_get_ticket", {"ticket_id": cid})
            if not other.ok:
                continue
            o = Ticket(other.response)
            if o.merged_into or o.customer != t.customer or (o.order_id and o.order_id != oid):
                continue
            if not self._same(self._signature(textparse.clean(o.text)), mine):
                continue
            oc = timeutil.parse_dt(o.created)
            if oc and mine_created and oc != mine_created:
                earlier = oc < mine_created
            else:
                earlier = cid in before
            if earlier:
                return cid
        return None

    def _signature(self, text):
        """What a message asks for, to tell duplicates (same request) from different requests."""
        wants = textparse.wants(text)
        probs = textparse.clauses(text)
        kinds = frozenset(["%s:%s" % kv for kv in wants.items()] + [k for k, _, _ in probs])
        today = timeutil.local(self.now).date() if self.now else None
        dates = frozenset(textparse.dates_in(text, today)) if today else frozenset()
        noise = {"please", "thanks", "thank", "hi", "hello", "again", "sorry", "today", "yesterday", "just", "still",
                 "really", "very", "didn't", "did", "arrive", "come", "got", "get", "turned", "never"}
        items = frozenset(t for _, c, _ in probs for t in textparse.words(c)
                          if t not in textparse.STOP and t not in noise and len(t) > 2
                          and not textparse.GENERIC & {t, t.rstrip("s")}
                          and not textparse.MISSING_RE.search(t) and not textparse.SPOILED_RE.search(t)
                          and not textparse.SAFETY_RE.search(t))
        return (kinds, dates, textparse.new_address(text), textparse.swap_request(text), items)

    @staticmethod
    def _same(a, b):
        if not a[0] or a[:4] != b[:4]:
            return False
        return not a[4] or not b[4] or bool(a[4] & b[4])

    # ------------------------------------------------------------------ the decision
    def decide(self):
        t = self.t
        self.text = textparse.clean(t.text)
        plan = {"customer": t.customer, "order_id": None, "actions": [], "notes": [], "asks": [], "handoffs": [],
                "money_cents": 0, "approval": None, "safety": False}
        wants = textparse.wants(self.text)
        probs = textparse.clauses(self.text)
        if probs and "swap" in wants and not re.search(r"\b(?:swap|switch)\b", self.text, re.I):
            wants.pop("swap")
        if probs and "skip" in wants and re.search(r"\bskipped\b", self.text, re.I) and \
                not re.search(r"\bskip (?:the |my |this |next )", self.text, re.I):
            wants.pop("skip")
        if not wants and not probs:
            if not self.text.strip() and not (t.text or "").strip():
                plan["asks"].append("Could you tell us a little more about what you need help with?")
            else:
                plan["handoffs"].append("request matches no rule")
            return self._finish(plan)

        if wants.get("cancel") == "yes" and ({"pause", "skip"} & set(wants)):
            plan["asks"].append("Would you like to cancel your subscription completely, or just pause or skip a "
                                "box? Tell us which and we'll sort it.")
            for k in ("cancel", "pause", "skip"):
                wants.pop(k, None)
        elif "pause" in wants and "skip" in wants:
            plan["asks"].append("Would you like to skip a single box, or pause your subscription for a while?")
            wants.pop("pause")
            wants.pop("skip")

        for kind in ("cancel", "pause", "skip", "swap", "address"):
            if kind in wants:
                getattr(self, "_" + kind)(plan, wants[kind])
        if probs:
            self._complaints(plan, probs)
        return self._finish(plan)

    def _finish(self, plan):
        t = self.t
        customer = t.customer
        if not customer and self._order is not _UNSET and self._order:
            customer = self._order.customer
        plan["customer"] = customer
        real = [a for a in plan["actions"] if a["type"] != "handoff"]
        plan["money_cents"] = sum(a.get("cents", 0) for a in real if a["type"] in ("refund", "credit"))
        office = bool(customer) and customer.lower().startswith(config.OFFICE_PREFIX)
        if real:
            channel = config.OFFICE_CHANNEL if office else None
            if not office and plan.get("accounts_approval"):
                channel = config.ACCOUNTS_CHANNEL
            if not office and plan.pop("over_limit", False):
                channel = config.ACCOUNTS_CHANNEL if plan.get("accounts_approval") else config.DEFAULT_APPROVAL_CHANNEL
                if not channel:
                    plan["actions"] = [a for a in plan["actions"] if a["type"] not in ("refund", "credit")]
                    plan["handoffs"].append("above the one-meal limit and no approval channel is named")
                    plan["money_cents"] = 0
                    real = [a for a in plan["actions"] if a["type"] != "handoff"]
            plan.pop("over_limit", None)
            if channel and real:
                what = "; ".join(self._describe(a) for a in real)
                plan["approval"] = {"channel": channel, "reason": "Ticket %s (order %s, customer %s): %s" % (
                    t.id, plan.get("order_id") or "-", customer, what)}
        plan.pop("over_limit", None)
        plan.pop("accounts_approval", None)
        return plan

    @staticmethod
    def _describe(a):
        if a["type"] in ("refund", "credit"):
            return "%s %s for %s" % (a["type"], money(a["cents"]), ", ".join(l["name"] for l in a["lines"]))
        return a["type"] + " " + str(a.get("week") or a.get("meal") or a.get("address") or a.get("sub") or "")

    # ------------------------------------------------------------------ subscription requests
    def _need_sub(self, plan, with_day=True):
        if self.now is None:
            plan["handoffs"].append("no world clock to decide the cutoff")
            return None
        sub = self.sub()
        if sub is None:
            plan["handoffs"].append("subscription not found")
            return None
        if with_day and timeutil.day_key(sub.day) is None:
            plan["handoffs"].append("delivery day of the subscription unknown")
            return None
        return sub

    def _today(self):
        return timeutil.local(self.now).date()

    def _cancel(self, plan, how):
        if how != "yes":
            plan["asks"].append("Just to be sure: would you like us to cancel your subscription? Reply 'yes, cancel "
                                "my subscription' and we'll do it.")
            return
        sub = self.sub()
        if sub is None:
            plan["handoffs"].append("subscription not found")
            return
        sid = self._sub_id_used
        plan["actions"].append({"id": "cancel:%s" % sid, "type": "cancel", "sub": sid,
                                "key": "cancel:%s" % sid, "ok_text": "We've cancelled your subscription."})

    def _pause(self, plan, how):
        if how != "yes":
            plan["asks"].append("Just to be sure: would you like us to pause your subscription? Please tell us "
                                "which week you'd like it to start again.")
            return
        sub = self._need_sub(plan)
        if sub is None:
            return
        dates = textparse.dates_in(self.text, self._today())
        box, late = timeutil.pick_box(self.now, sub.day, None, self.rules)
        if dates:
            until = timeutil.week_label(dates[-1])
        elif textparse.weeks_count(self.text) and box:
            until = timeutil.week_label(box + timedelta(days=7 * textparse.weeks_count(self.text)))
        else:
            plan["asks"].append("Which week would you like your subscription to start again?")
            return
        sid = self._sub_id_used
        text = "We've paused your subscription until %s." % until
        if late:
            text += (" This week's box has already been packed, so it will still arrive; the pause starts with the "
                     "following box.")
        plan["actions"].append({"id": "pause:%s" % until, "type": "pause", "sub": sid, "week": until,
                                "key": "pause:%s:%s" % (sid, until), "ok_text": text})

    def _skip(self, plan, how):
        sub = self._need_sub(plan)
        if sub is None:
            return
        sid = self._sub_id_used
        dates = textparse.dates_in(self.text, self._today())
        targets = []
        if dates:
            for d in dates[:config.MAX_SKIP_WEEKS]:
                targets.append(timeutil.pick_box(self.now, sub.day, d, self.rules))
        else:
            first, late = timeutil.pick_box(self.now, sub.day, None, self.rules)
            n = max(1, min(textparse.weeks_count(self.text) or 1, config.MAX_SKIP_WEEKS))
            targets = [(first + timedelta(days=7 * i) if first else None, late) for i in range(n)]
        seen = set()
        for box, late in targets:
            if box is None:
                plan["handoffs"].append("no open box found to skip")
                continue
            label = timeutil.week_label(box)
            if label in seen:
                continue
            seen.add(label)
            if late:
                text = ("That box had already closed for packing, so your skip applies to the following week's box "
                        "(%s)." % label)
            else:
                text = "We've skipped your box for %s." % label
            plan["actions"].append({"id": "skip:%s" % label, "type": "skip", "sub": sid, "week": label,
                                    "key": "skip:%s:%s" % (sid, label), "ok_text": text})

    def _swap(self, plan, how):
        sub = self._need_sub(plan)
        if sub is None:
            return
        meal = textparse.swap_request(self.text)
        if not meal:
            plan["asks"].append("Which meal would you like instead? Tell us its name and we'll swap it in.")
            return
        rec = None
        mt = [x for x in textparse.words(meal) if x not in textparse.STOP]
        for m in sub.meals:
            nt = [x for x in textparse.words(m["name"]) if x not in textparse.STOP]
            if nt and (nt == mt or (set(mt) and set(mt) <= set(nt)) or (set(nt) and set(nt) <= set(mt))):
                rec = m
                break
        name = rec["name"] if rec and rec["name"] else meal
        declared = sub.allergens
        if declared:
            hit = {a for a in declared if re.search(r"\b" + re.escape(a) + r"s?\b", meal.lower())}
            if rec and rec["allergens"] is not None:
                hit |= {a for a in declared if a in rec["allergens"]}
            elif not hit:
                plan["handoffs"].append("allergens of '%s' cannot be checked" % meal)
                return
            if hit:
                plan["notes"].append("I'm sorry, we can't swap in %s: it contains %s, which your subscription lists "
                                     "as an allergen. Your box stays as it is, and you're welcome to pick another "
                                     "meal." % (name, ", ".join(sorted(hit))))
                return
        sid = self._sub_id_used
        box, late = timeutil.pick_box(self.now, sub.day, None, self.rules)
        if late:
            plan["actions"].append({"id": "swap-late", "type": "handoff", "text":
                                    "The packing cutoff for this week's box has passed, so the swap to %s applies to "
                                    "the following week's box; a colleague will set it up." % name})
            plan["handoffs"].append("late swap to apply to the following week")
            return
        plan["actions"].append({"id": "swap:%s" % norm(name), "type": "swap", "sub": sid, "meal": name,
                                "key": "swap:%s:%s" % (sid, norm(name)),
                                "ok_text": "We've swapped %s into your next box." % name})

    def _address(self, plan, how):
        addr = textparse.new_address(self.text)
        if not addr:
            plan["asks"].append("What is the new delivery address? Please reply with the full address and we'll "
                                "update it.")
            return
        oid = self.order_id()
        order = self.order()
        if not oid or order is None:
            plan["asks"].append("Which order is the new address for? Please send us the order number.")
            return
        if order.customer and self.t.customer and order.customer != self.t.customer:
            plan["handoffs"].append("order belongs to another customer")
            return
        if self.now is None:
            plan["handoffs"].append("no world clock to decide the cutoff")
            return
        # the delivery day comes from the subscription when there is one, else from the order's own delivery date
        day = None
        sub = self.sub()
        if sub is not None:
            day = timeutil.day_key(sub.day)
        if day is None:
            delivered = timeutil.parse_dt(order.delivered_at, timeutil.tzinfo(order.tz))
            day = timeutil.DAYS[delivered.weekday()] if delivered else None
            if day not in config.CUTOFFS:
                day = None
        if day is None:
            plan["handoffs"].append("delivery day of the order unknown")
            return
        plan["order_id"] = oid
        box, late = timeutil.pick_box(self.now, day, None, self.rules)
        if late:
            label = timeutil.week_label(box) if box else "the following week"
            plan["actions"].append({"id": "address-late", "type": "defer", "order_id": oid, "address": addr,
                                    "week": label, "key": "address-late:%s:%s" % (oid, norm(addr)[:60]),
                                    "ok_text": "The packing cutoff for this week's box has passed, so the new address "
                                               "can't go on the box that is already packed. It applies to the "
                                               "following week's box (%s)." % label})
            return
        key = "address:%s:%s" % (oid, norm(addr)[:60])
        plan["actions"].append({"id": "address:%s" % oid, "type": "address", "order_id": oid, "address": addr,
                                "key": key, "ok_text": "We've updated the delivery address to %s." % addr})

    # ------------------------------------------------------------------ complaints (R4, R5, R9-R11, contract 14)
    def _complaints(self, plan, probs):
        t = self.t
        if any(k == "safety" or SAFETY(c) for k, c, _ in probs):
            plan["safety"] = True
        oid = self.order_id()
        order = self.order()
        if not oid:
            plan["asks"].append("Which order is this about? Please send us the order number.")
            return
        if order is None:
            plan["handoffs"].append("order %s not found" % oid)
            return
        plan["order_id"] = oid
        if order.customer and t.customer and order.customer != t.customer:
            plan["handoffs"].append("order belongs to another customer")
            return
        if order.final_sale or order.gift_card:
            plan["handoffs"].append("final-sale or gift-card order: a person decides")
            plan["notes"].append("Thanks for letting us know. Because of the type of order, we're reviewing this "
                                 "with the team before we can say what we can do.")
            return
        delivered = timeutil.parse_dt(order.delivered_at, timeutil.tzinfo(order.tz))
        if delivered is None or self.now is None:
            plan["handoffs"].append("delivery date or clock unknown: window cannot be checked")
            return
        if self.now > delivered + timedelta(days=config.REPORT_WINDOW_DAYS):
            plan["handoffs"].append("reported after %d days" % config.REPORT_WINDOW_DAYS)
            plan["notes"].append("Thanks for letting us know. This was reported a little after our usual %d days, so "
                                 "a colleague will review it and come back to you." % config.REPORT_WINDOW_DAYS)
            return
        lines = order.lines
        if not lines:
            plan["handoffs"].append("order contents unknown")
            return
        picked = {"missing": {}, "spoiled": {}}
        unclear = False
        whole_box = False
        last_idx = []
        for kind, clause, kw_part in probs:
            cat = "missing" if kind == "missing" else "spoiled"
            idx, ambiguous = textparse.match_lines(clause, lines)
            if not idx and not ambiguous and last_idx and textparse.refers_back(clause):
                idx = list(last_idx)  # "the lamb was spoiled, it smelled off": the same item again
            last_idx = idx or last_idx
            if ambiguous and not idx:
                unclear = True
                continue
            if not idx and kind == "missing" and textparse.WHOLE_BOX_RE.search(clause):
                whole_box = True
                continue
            if not idx and len(lines) == 1:
                idx = [0]
            if not idx:
                amts = textparse.amounts(clause) or textparse.amounts(self.text)
                if len(amts) == 1:
                    hits = [i for i, l in enumerate(lines) if l["price"] is not None
                            and cents(Decimal(l["price"])) == cents(amts[0])]
                    idx = hits[:1]
                if not idx:
                    if kind == "safety":
                        plan["handoffs"].append("safety complaint without an item the rules cover")
                    else:
                        unclear = True
                    continue
            single = len(idx) == 1
            for i in idx:
                n = textparse.count_in(kw_part) or (textparse.count_in(clause) if single else None) or 1
                n = max(1, min(n, lines[i]["qty"]))
                picked[cat][i] = max(picked[cat].get(i, 0), n)
        if whole_box:
            picked["missing"] = {i: l["qty"] for i, l in enumerate(lines)}
        if unclear and not any(picked.values()):
            plan["asks"].append("Which item was affected? Please tell us its name so we can put it right.")
            return
        if unclear:
            plan["asks"].append("We couldn't tell which item you meant for one part of your message: which item "
                                "was it?")
        photo = textparse.has_photo(self.text) or t.photo
        old = self.rules == config.RULES_OLD
        refs = {"missing": "refund", "spoiled": "credit" if old else "refund"}
        units = 0
        for cat in ("missing", "spoiled"):
            if not picked[cat]:
                continue
            if cat == "spoiled" and not photo:
                plan["asks"].append("Could you send us a photo of the %s? As soon as we have it we'll sort out store "
                                    "credit." % self._names(lines, picked[cat]))
                continue
            plines = []
            for i, n in sorted(picked[cat].items()):
                if lines[i]["price"] is None:
                    plan["handoffs"].append("price of '%s' unknown" % lines[i]["name"])
                    continue
                plines.append({"key": lines[i]["key"], "name": lines[i]["name"], "count": n,
                               "cents": cents(Decimal(lines[i]["price"]) * n)})
            if not plines:
                continue
            units += sum(l["count"] for l in plines)
            label = "Missing item" if cat == "missing" else "Spoiled item (photo supplied)"
            plan["actions"].append({
                "id": (refs[cat] if cat == "missing" or old else "refund-spoiled") + ":" + oid, "type": refs[cat], "order_id": oid, "lines": plines,
                "cents": sum(l["cents"] for l in plines),
                "reason": "%s: %s (ticket %s)" % (label, ", ".join("%s x%d" % (l["name"], l["count"])
                                                                 for l in plines), t.id)})
        if units > config.AUTO_MAX_UNITS:
            plan["over_limit"] = True
        if not old:  # R4 (change order): a missing-item refund above EUR 20 needs Aoife's approval in #accounts
            missing = sum(a["cents"] for a in plan["actions"] if a["id"] == "refund:" + oid)
            if missing > config.MISSING_APPROVAL_OVER_CENTS:
                plan["accounts_approval"] = True

    @staticmethod
    def _names(lines, picked):
        names = [lines[i]["name"] for i in sorted(picked) if lines[i]["name"]]
        return " and ".join(names) if names else "item"


def SAFETY(clause):
    return bool(textparse.SAFETY_RE.search(clause))
