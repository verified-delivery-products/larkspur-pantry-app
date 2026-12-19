"""The Larkspur Pantry box desk."""
import hashlib
import re
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from . import config as C
from . import parse as P
from .records import cents, get_lines, match_line, minor_of, price_lines
from .timeutil import box_timing, get_tz, parse_dt, parse_now, week_label
from .worldio import Client, pick, sub_record

TERMINAL = ("done", "handed_off", "merged", "approval_rejected", "awaiting_settlement")


_CHANGE_AT = parse_now(C.CHANGE_AT)


def _cutoffs(rules):
    return C.CUTOFFS_V1 if rules == "v1" else C.CUTOFFS_V2


class _Refused(Exception):
    pass


def fmt(minor):
    return f"{C.CURRENCY_SYMBOL}{(Decimal(int(minor)) / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def res(status, summary):
    return {"status": status, "summary": summary}


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y")
    return bool(v)


APPROVE_WORDS = {"approved", "approve", "granted", "accepted", "yes"}
REJECT_WORDS = {"rejected", "reject", "denied", "deny", "declined", "refused", "no"}


def word_decision(v):
    if isinstance(v, bool):
        return "approved" if v else "rejected"
    if isinstance(v, str):
        w = v.strip().lower()
        if w in APPROVE_WORDS:
            return "approved"
        if w in REJECT_WORDS:
            return "rejected"
    return None


def read_decision(payload):
    """Only an explicit word counts; an envelope's "status": "ok" is not a decision."""
    boxes = [payload] + [payload[k] for k in ("approval", "data", "decision") if isinstance(payload.get(k), dict)]
    for box in boxes:
        for k in ("decision", "outcome", "result", "verdict", "resolution", "state", "status", "approved"):
            d = word_decision(box.get(k))
            if d:
                return d
    return None


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version = version
        self.store = store
        self._log = log
        self.llm = llm  # unused: the desk is fully rule based
        self.w = Client(world)
        self.tz = get_tz(C.TZ)

    def log(self, event, **kw):
        if self._log:
            try:
                self._log(event, **kw)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ entry
    def handle(self, delivery):
        delivery = delivery or {}
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        now = parse_now(delivery.get("virtual_now"))
        if kind.startswith("approval"):
            return self._approval(payload)
        if kind == "refund.settled":
            return self._settled(payload)
        tid = self._ticket_id(payload)
        if tid:
            return self._ticket(tid, payload, now)
        if kind.startswith("schedule."):
            if kind == "schedule.packing_report":
                return self._packing_report(payload, now)
            return res("handled", "nothing to do")
        if payload.get("approval_id") and read_decision(payload):
            return self._approval(payload)
        return res("rejected", f"nothing to act on in {kind or 'delivery'}")

    @staticmethod
    def _ticket_id(payload):
        for k in ("ticket_id", "ticket"):
            v = payload.get(k)
            if isinstance(v, dict):
                v = v.get("id") or v.get("ticket_id")
            if v not in (None, ""):
                return str(v)
        return None

    # ------------------------------------------------------------- step helpers
    def _save(self, tid, st):
        self.store.put("ticket", tid, st)

    def _once(self, st, tid, name, fn):
        """Run a side effect once; mark it done only after it succeeded."""
        if st["steps"].get(name):
            return
        fn()
        st["steps"][name] = True
        self._save(tid, st)

    def _reply(self, st, tid, purpose, body):
        def go():
            a = self.w.call("helpdesk_reply", {
                "ticket_id": tid, "text": f"{body}\n\n{C.SIGNATURE}",
                "idempotency_key": f"reply:{tid}:r{st['round']}:{purpose}"})
            if not a.ok:
                self.log("reply_refused", ticket=tid, error=a.error)
        self._once(st, tid, f"reply:{purpose}", go)

    def _set_status(self, st, tid, status):
        def go():
            self.w.call("helpdesk_set_status", {"ticket_id": tid, "status": status,
                                                "idempotency_key": f"status:{tid}:r{st['round']}:{status}"})
        self._once(st, tid, f"status:{status}", go)

    def _channel_for(self, st):
        return C.OFFICE_CHANNEL if st["ctx"].get("office") else C.HANDOFF_CHANNEL

    def _handoff(self, st, tid, reason, customer_text=None):
        ctx = st["ctx"]

        def post():
            a = self.w.call("teamchat_post", {
                "channel": self._channel_for(st),
                "text": f"Ticket {tid} (order {ctx.get('order_id') or '?'}, "
                        f"{'subscription ' + ctx['sub_id'] + ', ' if ctx.get('sub_id') else ''}customer {ctx.get('customer') or '?'}) "
                        f"needs a person: {reason}",
                "idempotency_key": f"handoff:{tid}:r{st['round']}:{P.slug(reason)[:60]}"})
            if not a.ok:  # e.g. channel_unknown: still reply and record the hand-off
                self.log("handoff_post_refused", ticket=tid, error=a.error)
        self._once(st, tid, "handoff_post:" + P.slug(reason)[:40], post)
        self._reply(st, tid, "handoff", customer_text or
                    "Thanks for getting in touch. A colleague will follow up with you shortly.")
        self._set_status(st, tid, "pending")
        if st["status"] != "payment_failed":
            st["status"] = "handed_off"
        st["summary"] = f"handed to a person: {reason}"
        self._save(tid, st)
        return res("handled", st["summary"])

    def _ask(self, st, tid, body, summary):
        self._reply(st, tid, "ask", body)
        self._set_status(st, tid, "pending")
        st["status"] = "asked"
        st["summary"] = f"asked the customer: {summary}"
        self._save(tid, st)
        return res("handled", st["summary"])

    # ------------------------------------------------------------------ ticket
    def _ticket(self, tid, payload, now):
        with self.store.named_lock(f"ticket:{tid}"):
            st = self.store.get("ticket", tid)
            if st and st["status"] in TERMINAL:
                return res("handled", st["summary"])
            if st and st["status"] == "waiting_approval":
                return res("deferred", st["summary"])
            a = self.w.call("helpdesk_get_ticket", {"ticket_id": tid})
            if not a.ok:
                return res("rejected", f"ticket {tid}: {a.error}")
            rec = sub_record(a.data, "ticket")
            tbox = payload.get("ticket") if isinstance(payload.get("ticket"), dict) else {}
            text = pick(rec, a.data, ["text", "body", "message", "description", "content"]) \
                or tbox.get("text") or payload.get("text") or payload.get("message") or ""
            text = str(text)
            cust = pick(rec, a.data, ["customer", "customer_id", "requester"]) or payload.get("customer") \
                or tbox.get("customer") or ""
            if isinstance(cust, dict):
                cust = cust.get("id") or cust.get("customer_id") or ""
            cust = str(cust)
            if pick(rec, a.data, ["merged_into", "merged_into_ticket_id", "merged_into_id"]):
                st = st or self._new_state("", {})
                st["status"], st["summary"] = "merged", "ticket already merged; no reply"
                self._save(tid, st)
                return res("handled", st["summary"])
            oid = pick(rec, a.data, ["order_id", "order"]) or payload.get("order_id") or tbox.get("order_id")
            ctx = {
                "customer": cust, "order_id": str(oid) if oid else None, "text": text,
                "sub_id": str(pick(rec, a.data, ["subscription_id", "subscription", "sub_id"])
                              or payload.get("subscription_id") or "") or None,
                "attachments": bool(pick(rec, a.data, ["attachments", "photos", "images"])
                                    or payload.get("attachments")),
                "office": cust.startswith(C.OFFICE_PREFIX),
            }
            if not ctx["sub_id"]:
                ctx["sub_id"] = P.sub_id_in(text)
            h = hashlib.sha256(text.encode()).hexdigest()[:16]
            if st:
                rules = st.get("rules") or "v1"          # records older than the change keep the old rules
            else:
                rules = "v1" if (now is not None and now < _CHANGE_AT) else "v2"
            if st and st["hash"] == h:
                if st["status"] == "asked":      # re-sent message: do not ask again
                    return res("handled", st["summary"])
            else:                                # new message (or a customer's follow-up on this ticket)
                st = self._new_state(h, ctx, st)
            st["rules"] = rules
            st["ctx"].update({k: v for k, v in ctx.items() if v not in (None, "")})
            self._save(tid, st)
            if st.get("plan") and st["status"] in ("payment_failed", "in_progress"):
                return self._run_plan(st, tid, now)   # finish exactly the missing steps
            return self._decide(st, tid, now)

    @staticmethod
    def _new_state(h, ctx, prev=None):
        return {"status": "new", "hash": h, "ctx": dict(ctx), "steps": {}, "plan": None, "summary": "",
                "round": (prev["round"] + 1) if prev else 0,
                "paid_claims": dict(prev["paid_claims"]) if prev else {}}

    def _decide(self, st, tid, now):
        text = st["ctx"]["text"]
        acts = P.intents(text)
        complaint = P.is_complaint(text)
        if complaint and set(acts) <= {"address"}:
            acts = []
        if complaint and not acts:
            return self._complaint(st, tid, now)
        if complaint or len(acts) != 1:
            return self._handoff(st, tid, "request unclear or mixes several things")
        act = acts[0]
        if act == "cancel":
            return self._handoff(st, tid, "cancellation needs a person",
                                 "Thanks for letting us know. A colleague will be in touch shortly to confirm "
                                 "your cancellation with you.")
        return self._action(st, tid, now, act)

    # -------------------------------------------------------------- complaints
    def _complaint(self, st, tid, now):
        ctx = st["ctx"]
        oid = ctx.get("order_id")
        if not oid:
            return self._ask(st, tid, "Sorry about that! Could you tell us your order number so we can look into it?",
                             "order number")
        # duplicate tickets: the first ticket about an order survives, later ones merge into it
        inserted, first = self.store.put_if_absent("complaint_order", oid, tid)
        if not inserted and first != tid:
            return self._merge(st, tid, first, now)
        o = self.w.call("orders_get", {"order_id": oid})
        if not o.ok:
            if o.not_found:
                return self._ask(st, tid, f"Sorry about that! We couldn't find order {oid}. "
                                          "Could you double-check the order number for us?", "order number")
            return self._handoff(st, tid, f"order lookup refused: {o.error}")
        rec = sub_record(o.data, "order")
        if not ctx.get("customer"):
            ctx["customer"] = str(pick(rec, o.data, ["customer", "customer_id"]) or "")
        ctx["office"] = bool(ctx.get("office")) or ctx["customer"].startswith(C.OFFICE_PREFIX)
        flags = pick(rec, o.data, ["flags"]) or []
        for f in C.FLAGGED_ORDER_FLAGS:
            if truthy(pick(rec, o.data, [f])) or (isinstance(flags, (list, tuple)) and f in flags) \
                    or (isinstance(flags, dict) and truthy(flags.get(f))):
                return self._handoff(st, tid, f"order is {f}; no rule for refunds",
                                     "Thanks for getting in touch. A colleague will follow up with you shortly "
                                     "about this order.")
        # refund window, counted from delivered_at in the order's own time zone
        otz = get_tz(str(pick(rec, o.data, ["tz", "timezone"]) or C.TZ))
        draw = pick(rec, o.data, ["delivered_at", "delivered", "delivery_date"])
        delivered = parse_dt(draw, otz)
        if delivered is None or now is None:
            return self._handoff(st, tid, "delivery date or world clock unavailable")
        if len(str(draw).strip()) <= 10:
            delivered += timedelta(days=1)
        if now > delivered + timedelta(days=C.REFUND_WINDOW_DAYS):
            return self._handoff(st, tid, f"claim is outside the {C.REFUND_WINDOW_DAYS}-day window",
                                 "Thanks for letting us know. As this is a little past our usual window, a "
                                 "colleague will take a look and follow up with you.")
        total = minor_of(pick(rec, o.data, ["total", "total_minor", "total_cents", "order_total"]), True) or 0
        lines = price_lines(get_lines(rec, o.data), total)
        text = ctx["text"]
        payable, asks = [], []
        if P.whole_box_missing(text):
            payable.append({"kind": "missing", "item": "whole box", "count": 1, "amount": total})
        else:
            amts = P.amounts(text)
            generic_done = False
            ck = P.clause_kinds(text)
            sent_of = [si for si, _ in P.clause_list(text)]
            # (sentence, kind) pairs already covered by a clause that names an order line: a further
            # clause of the same sentence ("it smelled off") describes that item, it is not a new one
            matched_at = {(sent_of[i], k) for i, (cl_, k) in enumerate(ck)
                          if k and match_line(cl_, lines)[0]}
            for ci, (clause, kind) in enumerate(ck):
                if kind is None:
                    continue
                si = sent_of[ci]
                direct = bool(P.MISSING_RE.search(clause) or P.SPOILED_RE.search(clause))
                ln, how = match_line(clause, lines)
                if ln:
                    if ln["unit"] is None:
                        return self._handoff(st, tid, f"no price on the order line {ln['name']}")
                    cnt = min(P.count_in(clause), ln["qty"])
                    c = next((x for x in payable if x["kind"] == kind and x["item"] == ln["name"]), None)
                    if c:
                        c["count"] = max(c["count"], cnt)
                        c["amount"] = ln["unit"] * c["count"]
                    else:
                        payable.append({"kind": kind, "item": ln["name"], "count": cnt, "amount": ln["unit"] * cnt,
                                        "unit": ln["unit"], "qty": ln["qty"]})
                elif direct and not generic_done and (si, kind) not in matched_at:
                    if how == "none" and len(amts) == 1:
                        payable.append({"kind": kind, "item": "item", "count": 1, "amount": cents(amts[0] * 100)})
                        generic_done = True
                    elif len(amts) > 1:
                        asks.append("which amount you'd like us to look at (we found several in your message)")
                    else:
                        asks.append("which item it was (e.g. the name of the meal)")
            if not payable and not asks:
                if len(amts) == 1 and (P.MISSING_RE.search(text) or P.SPOILED_RE.search(text)):
                    kind = "spoiled" if P.SPOILED_RE.search(text) and not P.MISSING_RE.search(text) else "missing"
                    payable.append({"kind": kind, "item": "item", "count": 1, "amount": cents(amts[0] * 100)})
                else:
                    asks.append("which item it was (e.g. the name of the meal)")
        photo = P.has_photo(text, ctx.get("attachments"))
        needs_photo, pay2 = [], []
        for c in payable:
            if c["kind"] == "spoiled" and not photo:
                needs_photo.append(c["item"])
                continue
            done = st["paid_claims"].get(f"{c['kind']}:{c['item']}", 0)
            if done:
                if c["count"] - done <= 0:
                    continue
                c = dict(c, count=c["count"] - done)
                if "unit" in c:
                    c["amount"] = c["unit"] * c["count"]
            pay2.append(c)
        payable = pay2
        rt = sum(c["amount"] for c in payable if c["kind"] == "missing")
        ct = sum(c["amount"] for c in payable if c["kind"] == "spoiled")
        money = min(rt + ct, total) if total else rt + ct
        approvals = []
        if payable:
            if ctx["office"]:
                approvals.append({"role": "office", "channel": C.OFFICE_CHANNEL, "approver": C.OFFICE_APPROVER})
            v2 = st.get("rules") == "v2"
            missing_money = min(rt, total) if total else rt
            if money >= C.APPROVAL_THRESHOLD_MINOR or (v2 and missing_money > C.MISSING_APPROVAL_MINOR):
                approvals.append({"role": "accounts", "channel": C.ACCOUNTS_CHANNEL, "approver": C.ACCOUNTS_APPROVER})
            for ap in approvals:
                ap.update(amount=money, approval_id=None, decision=None, requested=False)
        st["plan"] = {"kind": "complaint", "order_id": oid, "claims": payable, "asks": asks,
                      "needs_photo": needs_photo, "approvals": approvals, "total": total,
                      "refund_total": rt, "credit_total": ct}
        self._save(tid, st)
        if not payable:
            return self._ask_complaint(st, tid)
        return self._run_plan(st, tid, now)

    @staticmethod
    def _photo_tail(st):
        return "We'll sort out your refund" if st.get("rules") == "v2" else "We'll sort out store credit"

    def _ask_complaint(self, st, tid):
        plan = st["plan"]
        bits = []
        if plan["asks"]:
            bits.append("could you tell us " + " and ".join(plan["asks"]) + "?")
        if plan["needs_photo"]:
            bits.append("for the spoiled " + ", ".join(plan["needs_photo"]) + ", could you send us a photo? " +
                        self._photo_tail(st) + " as soon as we have it.")
        body = "Sorry about that! To help us put it right, " + " Also, ".join(bits)
        what = plan["asks"] + (["photo of spoiled items"] if plan["needs_photo"] else [])
        return self._ask(st, tid, body, "; ".join(what))

    def _merge(self, st, tid, first, now):
        ctx = st["ctx"]
        a = self.w.call("helpdesk_merge", {"ticket_id": tid, "into_ticket_id": first,
                                           "idempotency_key": f"merge:{tid}:{first}"})
        if not a.ok:
            return self._handoff(st, tid, f"could not merge into {first}: {a.error}")
        st["status"], st["summary"] = "merged", f"merged into {first}; no reply on this ticket"
        self._save(tid, st)
        with self.store.named_lock(f"ticket:{first}"):
            fst = self.store.get("ticket", first)
            if fst and fst["status"] == "asked" and fst.get("ctx"):
                # the customer is answering our question: continue the first ticket with the new words
                fst["ctx"]["text"] = f"{fst['ctx']['text']} {ctx['text']}"
                fst["ctx"]["attachments"] = bool(fst["ctx"].get("attachments") or ctx.get("attachments"))
                fst["round"] += 1
                fst["steps"] = {}
                self._save(first, fst)
                self._complaint(fst, first, now)
        return res("handled", st["summary"])

    # ---------------------------------------------------------------- actions
    def _register_sub(self, sub_id, day):
        with self.store.named_lock("subs_registry"):
            reg = self.store.get("subs_registry", "all", {})
            reg[str(sub_id)] = {"delivery_day": day}
            self.store.put("subs_registry", "all", reg)

    def _action(self, st, tid, now, act):
        ctx = st["ctx"]
        text = ctx["text"]
        oid, sub_id = ctx.get("order_id"), ctx.get("sub_id")
        address = None
        if act == "address":
            address = P.extract_address(text)
            if not address:
                return self._ask(st, tid, "Happy to help! What's the new delivery address, please?", "new address")
            if not oid:
                return self._ask(st, tid, "Happy to help! Which order is it for? Please send the order number.",
                                 "order number")
        order_rec = order_data = None
        if oid and (act == "address" or not sub_id):
            o = self.w.call("orders_get", {"order_id": oid})
            if not o.ok:
                if o.not_found:
                    return self._ask(st, tid, f"We couldn't find order {oid}. Could you double-check the number?",
                                     "order number")
                return self._handoff(st, tid, f"order lookup refused: {o.error}")
            order_data, order_rec = o.data, sub_record(o.data, "order")
            if not ctx.get("customer"):
                ctx["customer"] = str(pick(order_rec, order_data, ["customer", "customer_id"]) or "")
                ctx["office"] = ctx["customer"].startswith(C.OFFICE_PREFIX)
            sub_id = sub_id or pick(order_rec, order_data, ["subscription_id", "subscription"])
        if act != "address" and not sub_id:
            return self._handoff(st, tid, "cannot tell which subscription this is about")
        sub = subrec = None
        day = pick(order_rec, order_data, ["delivery_day", "day"]) if order_rec else None
        if order_rec and not day:
            otz = get_tz(str(pick(order_rec, order_data, ["tz", "timezone"]) or C.TZ))
            dv = parse_dt(pick(order_rec, order_data, ["delivered_at", "delivery_date"]), otz)
            day = dv.astimezone(otz).strftime("%a").lower() if dv else None
        if sub_id:
            s = self.w.call("orders_get_subscription", {"subscription_id": str(sub_id)})
            if not s.ok:
                if s.not_found:
                    return self._ask(st, tid, "We couldn't find that subscription. Could you send us your "
                                              "subscription number?", "subscription number")
                return self._handoff(st, tid, f"subscription lookup refused: {s.error}")
            sub, subrec = s.data, sub_record(s.data, "subscription")
            day = pick(subrec, sub, ["delivery_day", "day"]) or day
            cust = pick(subrec, sub, ["customer", "customer_id"])
            if cust and ctx.get("customer") and str(cust) != ctx["customer"]:
                return self._handoff(st, tid, "subscription belongs to a different customer")
            if not ctx.get("customer") and cust:
                ctx["customer"] = str(cust)
                ctx["office"] = ctx["customer"].startswith(C.OFFICE_PREFIX)
            if day:
                self._register_sub(sub_id, str(day).lower()[:3])
        if now is None or not day:
            return self._handoff(st, tid, "delivery day or world clock unavailable")
        dd = str(day).lower()[:3]
        cutoff = _cutoffs(st.get("rules")).get(dd)
        if not cutoff:
            k = self.w.call("kitchen_get_cutoffs", {})
            cutoff = (pick(k.data, k.data, ["cutoffs"]) or {}).get(dd) if k.ok else None
        timing = box_timing(now.astimezone(self.tz), dd, cutoff, self.tz) if cutoff else None
        if not timing:
            return self._handoff(st, tid, f"no packing cutoff known for {day}")
        late, tdate, tweek = timing["late"], timing["target_date"], timing["target_week"]
        late_note = (f" Our packing cutoff for this week's box ({cutoff}) has passed, so this applies to the "
                     f"following week's box instead (delivered {tdate:%A %d %B}).") if late else ""
        plan = {"kind": "action", "act": act, "sub_id": str(sub_id) if sub_id else None, "order_id": oid,
                "approvals": [], "late": late, "week": tweek, "delivery_day": dd}
        if act == "skip":
            plan.update(tool="subscription_skip", args={"subscription_id": str(sub_id), "week": tweek},
                        key=f"skip:{sub_id}:{tweek}",
                        done_text=f"We've skipped your box for {tdate:%A %d %B}.{late_note}")
        elif act == "pause":
            until = self._pause_until(P.extract_pause(text), tdate, now)
            if not until:
                return self._ask(st, tid, "Happy to pause your box! How long should we pause it for, or until "
                                          "which date?", "pause length")
            plan.update(tool="subscription_pause", args={"subscription_id": str(sub_id), "until_week": until},
                        key=f"pause:{sub_id}:{tweek}:{until}",
                        done_text=f"We've paused your box from {tdate:%A %d %B} until week {until}.{late_note}")
        elif act == "swap":
            _old, new = P.extract_swap(text)
            if not new:
                return self._ask(st, tid, "Happy to swap a meal! Which meal would you like instead?", "which meal")
            algs = pick(subrec, sub, ["allergens", "allergies"]) or []
            if isinstance(algs, str):
                algs = [a for a in re.split(r"[,;/]| and ", algs) if a.strip()]
            names = [str(a.get("name") if isinstance(a, dict) else a).strip().lower() for a in algs]
            hit = self._allergen_hit(new, names, pick(subrec, sub, ["meals"]) or [])
            if hit:
                st["status"], st["summary"] = "done", f"swap to {new} refused: contains {hit}"
                self._reply(st, tid, "final", f"Thanks for your swap request. We can't swap in {new} because it "
                            f"contains {hit}, which is declared as an allergen on your subscription. "
                            "Have a look at our other meals and let us know what you'd like instead.")
                self._set_status(st, tid, "solved")
                self._save(tid, st)
                return res("handled", st["summary"])
            plan.update(tool="subscription_swap", args={"subscription_id": str(sub_id), "meal": new},
                        key=f"swap:{sub_id}:{P.slug(new)}:{tweek}",
                        done_text=(f"We've swapped in {new} for your {tdate:%A %d %B} box." if not late else
                                   f"We've noted your swap to {new} for the following week's box "
                                   f"(delivered {tdate:%A %d %B}).{late_note}"))
        else:  # address
            plan.update(tool="orders_update_address", args={"order_id": oid, "address": address},
                        key=f"address:{oid}:{P.slug(address)}:{tweek}",
                        done_text=("We've updated the delivery address on your order." if not late else
                                   f"We've noted your new address for the following week's box "
                                   f"(delivered {tdate:%A %d %B}).{late_note}"))
        # these tools cannot be dated: a late swap/address is recorded and a person applies it to the next box
        plan["pending"] = bool(late and act in ("swap", "address"))
        if late and act == "address":
            nxt = self._following_order(ctx.get("customer"), tdate, oid)
            if nxt:
                # the following week's box exists as its own order: the address goes onto that one
                plan["pending"] = False
                plan["args"] = {"order_id": nxt, "address": address}
                plan["key"] = f"address:{nxt}:{P.slug(address)}:{tweek}"
        if ctx["office"]:
            plan["approvals"].append({"role": "office", "channel": C.OFFICE_CHANNEL, "approver": C.OFFICE_APPROVER,
                                      "amount": 0, "approval_id": None, "decision": None, "requested": False})
        st["plan"] = plan
        self._save(tid, st)
        return self._run_plan(st, tid, now)

    def _following_order(self, customer, tdate, current_oid):
        """Id of the customer's order due for delivery on `tdate` (the following week's box), if the world has one."""
        if not customer:
            return None
        r = self.w.call("orders_search", {"customer": str(customer)})
        if not r.ok:
            return None
        ids = pick(r.data, r.data, ["order_ids", "orders", "ids", "value"]) or []
        for i in ids if isinstance(ids, list) else []:
            i = str(i.get("id") if isinstance(i, dict) else i)
            if i == str(current_oid):
                continue
            o = self.w.call("orders_get", {"order_id": i})
            if not o.ok:
                continue
            rec = sub_record(o.data, "order")
            otz = get_tz(str(pick(rec, o.data, ["tz", "timezone"]) or C.TZ))
            dv = parse_dt(pick(rec, o.data, ["delivered_at", "delivery_date"]), otz)
            if dv and dv.astimezone(otz).date() == tdate:
                return i
        return None

    @staticmethod
    def _pause_until(pz, tdate, now):
        if not pz:
            return None
        if pz[0] == "week":
            return pz[1]
        if pz[0] == "weeks":
            return week_label(tdate + timedelta(days=7 * pz[1]))
        y, m, d = pz[1]
        y = y or (now.year if (m, d) >= (now.month, now.day) else now.year + 1)
        try:
            return week_label(tdate.replace(year=y, month=m, day=d))
        except ValueError:
            return None

    @staticmethod
    def _allergen_hit(new, names, meals):
        low = new.lower()
        for a in names:
            if a and (a in low or (a.endswith("s") and a[:-1] in low)):
                return a
        for m in meals if isinstance(meals, list) else []:
            if isinstance(m, dict):
                mname = str(m.get("name") or m.get("meal") or m.get("title") or "").lower()
                if mname and (mname in low or low in mname):
                    ml = m.get("allergens") or m.get("contains") or []
                    ml = [str(x).lower() for x in ml] if isinstance(ml, list) else [str(ml).lower()]
                    for a in names:
                        if a in ml:
                            return a
        return None

    # ----------------------------------------------------------------- the plan
    def _run_plan(self, st, tid, now):
        plan = st["plan"]
        for ap in plan["approvals"]:
            if ap["requested"]:
                continue
            what = f"refund/credit of {fmt(ap['amount'])}" if plan["kind"] == "complaint" else f"{plan['act']} change"
            a = self.w.call("teamchat_request_approval", {
                "channel": ap["channel"], "subject": tid, "amount": int(ap["amount"]),
                "reason": f"Ticket {tid}, order {plan.get('order_id') or '?'}: {what} needs {ap['approver']}'s approval",
                "idempotency_key": f"approval:{tid}:r{st['round']}:{ap['role']}"})
            if not a.ok:
                return self._handoff(st, tid, f"could not request approval in {ap['channel']}: {a.error}")
            aid = pick(sub_record(a.data, "approval"), a.data, ["approval_id", "id"])
            ap["requested"] = True
            ap["approval_id"] = str(aid) if aid else None
            if aid:
                self.store.put("approval", str(aid), {"ticket": tid})
            self.store.put("approval_subject", tid, {"ticket": tid})
            self._save(tid, st)
        if any(ap["decision"] == "rejected" for ap in plan["approvals"]):
            return self._approval_rejected(st, tid)
        if any(ap["decision"] != "approved" for ap in plan["approvals"]):
            who = " and ".join(ap["approver"] for ap in plan["approvals"] if ap["decision"] != "approved")
            st["status"] = "waiting_approval"
            st["summary"] = f"waiting for approval from {who}"
            self._set_status(st, tid, "pending")
            self._save(tid, st)
            return res("deferred", st["summary"])
        st["status"] = "in_progress"
        self._save(tid, st)
        if plan["kind"] == "complaint":
            return self._finish_complaint(st, tid)
        return self._finish_action(st, tid)

    def _approval_rejected(self, st, tid):
        st["status"], st["summary"] = "approval_rejected", "approval was rejected; nothing was changed"
        self._reply(st, tid, "final", "Thanks for your patience. We're not able to go ahead with this one "
                    "ourselves, so a colleague will be in touch with you.")
        self._set_status(st, tid, "pending")
        self._save(tid, st)
        return res("handled", st["summary"])

    def _pay_call(self, tool, args):
        """Payments: a small bounded number of retries with the same idempotency key, then None."""
        for _ in range(1 + C.MAX_PAYMENT_RETRIES):
            try:
                return self.w.call(tool, args)
            except Exception as e:  # noqa: BLE001
                self.log("payment_outage", tool=tool, error=str(e))
        return None

    def _fail_payment(self, st, tid, why):
        st["status"] = "payment_failed"
        return self._handoff(st, tid, why, "Thanks for your patience. We hit a snag processing this, so a "
                                           "colleague is following up with you directly.")

    def _finish_complaint(self, st, tid):
        plan, oid = st["plan"], st["plan"]["order_id"]
        with self.store.named_lock(f"order:{oid}"):
            if "exec" not in plan:
                pg = self._pay_call("payments_get", {"order_id": oid})
                if pg is None or not pg.ok:
                    return self._fail_payment(st, tid, "payments unavailable (could not read the order's balance)")
                prec = sub_record(pg.data, "payments")
                rem = minor_of(pick(prec, pg.data, ["remaining", "remaining_minor", "remaining_cents"]), True)
                if rem is None:
                    return self._fail_payment(st, tid, "order balance unreadable")
                paid_items = self.store.get("paid_items", oid, {})
                v2 = st.get("rules") == "v2"
                ex = {"refund": {"amount": 0, "items": {}}, "credit": {"amount": 0, "items": {}}}
                for c in plan["claims"]:
                    side = "refund" if (c["kind"] == "missing" or v2) else "credit"
                    if c["item"] in ("whole box", "item"):
                        amt, cnt = c["amount"], 1
                    else:   # one order is never paid twice for the same item
                        free = max(0, c.get("qty", c["count"]) - paid_items.get(c["item"], 0))
                        cnt = min(c["count"], free)
                        amt = c["unit"] * cnt
                    if cnt <= 0 or amt <= 0:
                        continue
                    ex[side]["amount"] += amt
                    ex[side]["items"][c["item"]] = ex[side]["items"].get(c["item"], 0) + cnt
                    ex[side].setdefault("claims", []).append([c["kind"], c["item"], cnt])
                ex["refund"]["amount"] = min(ex["refund"]["amount"], max(rem, 0))
                ex["credit"]["amount"] = min(ex["credit"]["amount"], max(rem - ex["refund"]["amount"], 0))
                ex["capped"] = (ex["refund"]["amount"] + ex["credit"]["amount"]) < \
                    plan["refund_total"] + plan["credit_total"]
                ex["refund"]["key"] = f"refund:{oid}:{tid}:r{st['round']}"
                ex["credit"]["key"] = f"credit:{oid}:{tid}:r{st['round']}"
                plan["exec"] = ex
                self._save(tid, st)
            ex = plan["exec"]
            for side, tool in (("refund", "payments_refund"), ("credit", "payments_issue_credit")):
                e = ex[side]
                if e["amount"] <= 0 or st["steps"].get(f"pay:{side}"):
                    continue
                r = self._pay_call(tool, {
                    "order_id": oid, "amount": int(e["amount"]),
                    "reason": f"{'Missing/spoiled' if st.get('rules') == 'v2' and any(k == 'spoiled' for k, _, _ in e.get('claims', [])) else ('Missing' if side == 'refund' else 'Spoiled')} items, ticket {tid}",
                    "idempotency_key": e["key"]})
                if r is None:
                    return self._fail_payment(st, tid, f"payments is down; {side} of {fmt(e['amount'])} not made")
                if not r.ok:
                    return self._fail_payment(st, tid, f"{side} refused: {r.error}")
                st["steps"][f"pay:{side}"] = True
                paid_items = self.store.get("paid_items", oid, {})
                for kind, item, n in e.get("claims") or [
                        ["missing" if side == "refund" else "spoiled", i, n] for i, n in e["items"].items()]:
                    paid_items[item] = paid_items.get(item, 0) + n
                    k = f"{kind}:{item}"
                    st["paid_claims"][k] = st["paid_claims"].get(k, 0) + n
                self.store.put("paid_items", oid, paid_items)
                if side == "refund":
                    rid = pick(sub_record(r.data, "refund"), r.data, ["refund_id", "id"])
                    lst = self.store.get("order_refunds", oid, [])
                    lst.append({"ticket": tid, "amount": e["amount"], "refund_id": str(rid) if rid else None,
                                "key": e["key"]})
                    self.store.put("order_refunds", oid, lst)
                self._save(tid, st)
        done_bits, ask_bits = [], []
        if ex["credit"]["amount"] > 0:
            done_bits.append(f"We've added {fmt(ex['credit']['amount'])} of store credit to your account.")
        if not done_bits and not ex["refund"]["amount"] and plan["claims"]:
            done_bits.append("We've already looked after those items, so there's nothing more to refund.")
        if ex.get("capped"):
            done_bits.append("The amount is limited to what remains on the order.")
        waiting = bool(plan["needs_photo"] or plan["asks"])
        if plan["needs_photo"]:
            ask_bits.append("For the spoiled " + ", ".join(plan["needs_photo"]) +
                            ", could you send us a photo? " + self._photo_tail(st) + " once we have it.")
        if plan["asks"]:
            ask_bits.append("Could you tell us " + " and ".join(plan["asks"]) + "?")
        refunding = ex["refund"]["amount"] > 0
        if refunding:
            # a card refund is not "done" until refund.settled arrives: say nothing about it now;
            # whatever else was done goes into the confirmation
            st["settle_note"] = " ".join(done_bits)
        bits = ask_bits if refunding else done_bits + ask_bits
        if bits:
            self._reply(st, tid, "final", "Sorry about that! " + " ".join(bits))
        if not waiting and not refunding:
            self._set_status(st, tid, "solved")
        elif waiting:
            self._set_status(st, tid, "pending")
        st["status"] = "asked" if waiting else ("awaiting_settlement" if refunding else "done")
        parts = [f"refund {fmt(ex['refund']['amount'])}"] if ex["refund"]["amount"] else []
        parts += [f"credit {fmt(ex['credit']['amount'])}"] if ex["credit"]["amount"] else []
        st["summary"] = ("paid: " + ", ".join(parts) if parts else "nothing to pay") + \
            ("; asked the customer for more" if waiting else "") + \
            ("; waiting for the refund to settle" if refunding else "")
        self._save(tid, st)
        return res("handled", st["summary"])

    def _finish_action(self, st, tid):
        plan = st["plan"]

        def do():
            if plan["pending"]:
                self.store.put("pending", plan["key"], {"act": plan["act"], "args": plan["args"],
                                                        "week": plan["week"], "ticket": tid})
                self.w.call("teamchat_post", {
                    "channel": self._channel_for(st),
                    "text": f"Ticket {tid}: late {plan['act']} {plan['args']} to apply to the box for "
                            f"{plan['week']}, not the box already packed.",
                    "idempotency_key": f"pending-note:{plan['key']}"})
                return
            a = self.w.call(plan["tool"], dict(plan["args"], idempotency_key=plan["key"]))
            if not a.ok:
                raise _Refused(a.error)
        try:
            self._once(st, tid, "action", do)
        except _Refused as e:
            return self._handoff(st, tid, f"{plan['act']} refused by the system: {e}")
        key = str(plan.get("sub_id") or plan.get("order_id"))
        with self.store.named_lock(f"changes:{key}"):
            ch = self.store.get("sub_changes", key, {})
            if not plan["pending"]:
                ch.setdefault("events", {})[plan["key"]] = {
                    "act": plan["act"], "week": plan["week"],
                    "until_week": plan["args"].get("until_week")}
                self.store.put("sub_changes", key, ch)
        self._reply(st, tid, "final", plan["done_text"])
        self._set_status(st, tid, "solved")
        st["status"], st["summary"] = "done", f"{plan['act']} done for week {plan['week']}" + \
            (" (late: following week)" if plan["late"] else "")
        self._save(tid, st)
        return res("handled", st["summary"])

    # --------------------------------------------------------------- approvals
    def _approval(self, payload):
        box = payload.get("approval") if isinstance(payload.get("approval"), dict) else {}
        aid = payload.get("approval_id") or box.get("approval_id") or box.get("id") or payload.get("id")
        subject = payload.get("subject") or box.get("subject")
        link = self.store.get("approval", str(aid)) if aid else None
        if not link and subject:
            link = self.store.get("approval_subject", str(subject))
        if not link:
            return res("rejected", "approval decision matches no request of ours")
        tid = link["ticket"]
        with self.store.named_lock(f"ticket:{tid}"):
            st = self.store.get("ticket", tid)
            if not st or not st.get("plan"):
                return res("rejected", "approval decision matches no stored plan")
            aps = st["plan"]["approvals"]
            ap = next((a for a in aps if aid and a.get("approval_id") == str(aid)), None)
            if ap is None and not any(a.get("approval_id") for a in aps):
                chan = payload.get("channel") or box.get("channel")
                cand = [a for a in aps if (not chan or a["channel"] == chan)]
                ap = cand[0] if len(cand) == 1 else None
            if ap is None:
                return res("rejected", "approval decision matches no request of ours")
            if subject and str(subject) not in (tid, str(st["plan"].get("order_id"))):
                return res("rejected", "approval subject does not match")
            if ap["decision"]:
                return res("handled", f"duplicate decision for approval {aid}; nothing repeated")
            d = read_decision(payload)
            if d is None and aid:
                g = self.w.call("teamchat_get_approval", {"approval_id": str(aid)})
                if g.ok:
                    d = read_decision(sub_record(g.data, "approval")) or read_decision(g.data)
            if d is None:
                return res("deferred", "approval decision unclear; nothing moved")
            ap["decision"] = d
            if aid and not ap.get("approval_id"):
                ap["approval_id"] = str(aid)
            self._save(tid, st)
            if st["status"] in TERMINAL:
                return res("handled", st["summary"])
            return self._run_plan(st, tid, None)

    def _settled(self, payload):
        box = payload.get("refund") if isinstance(payload.get("refund"), dict) else {}
        oid = payload.get("order_id") or box.get("order_id")
        rid = payload.get("refund_id") or box.get("refund_id") or box.get("id") or payload.get("id")
        tid = payload.get("ticket_id")
        if not oid and not tid:
            return res("rejected", "refund.settled names no order or ticket")
        recs = self.store.get("order_refunds", str(oid), []) if oid else []
        rec = next((r for r in recs if rid and r.get("refund_id") == str(rid)), None) \
            or next((r for r in recs if not r.get("confirmed")), None) or (recs[-1] if recs else None)
        tid = tid or (rec["ticket"] if rec else None)
        if not tid:
            return res("rejected", "refund.settled matches no refund of ours")
        amount = payload.get("amount") or box.get("amount") or (rec or {}).get("amount")
        mark = f"{oid}:{rid or (rec or {}).get('key') or amount}"
        with self.store.named_lock(f"ticket:{tid}"):
            if self.store.get("settled", mark):
                return res("handled", "settlement already confirmed to the customer")
            amt = minor_of(amount, True) if amount else None
            tst = self.store.get("ticket", str(tid)) or {}
            body = (f"Good news: your refund of {fmt(amt)} has settled to your card." if amt else
                    "Good news: your refund has settled to your card.")
            if tst.get("settle_note"):
                body += " " + tst["settle_note"]
            a = self.w.call("helpdesk_reply", {"ticket_id": str(tid), "text": f"{body}\n\n{C.SIGNATURE}",
                                               "idempotency_key": f"settled-reply:{mark}"})
            if not a.ok:
                self.log("settled_reply_refused", ticket=tid, error=a.error)
            if tst.get("status") == "awaiting_settlement":
                self.w.call("helpdesk_set_status", {"ticket_id": str(tid), "status": "solved",
                                                    "idempotency_key": f"status:{tid}:r{tst.get('round', 0)}:solved"})
                tst["status"], tst["summary"] = "done", "refund settled and confirmed to the customer"
                self.store.put("ticket", str(tid), tst)
            self.store.put("settled", mark, True)
            if rec is not None and oid:
                rec["confirmed"] = True
                self.store.put("order_refunds", str(oid), recs)
        return res("handled", "refund settlement confirmed to the customer")

    # ------------------------------------------------------------ packing report
    def _packing_report(self, payload, now):
        week = payload.get("week")
        if not week:
            if now is None:
                return res("rejected", "no week and no world clock for the packing report")
            week = week_label(now.astimezone(self.tz).date())
        week = str(week)
        with self.store.named_lock(f"report:{week}"):
            if self.store.get("report", week):
                return res("handled", f"packing report for {week} already filed")
            days = {}
            known = dict(_cutoffs("v1" if (now is not None and now < _CHANGE_AT) else "v2"))
            k = self.w.call("kitchen_get_cutoffs", {})
            if k.ok:
                known.update({str(d).lower()[:3]: c for d, c in (pick(k.data, k.data, ["cutoffs"]) or {}).items()})
            for dd in known:
                days[dd] = {"pack": 0, "skip": 0, "pause": 0, "cancel": 0, "swap": 0}
            for sid, meta in self.store.get("subs_registry", "all", {}).items():
                s = self.w.call("orders_get_subscription", {"subscription_id": sid})
                if not s.ok:
                    continue
                rec = sub_record(s.data, "subscription")
                day = str(pick(rec, s.data, ["delivery_day", "day"]) or meta.get("delivery_day") or "?").lower()[:3]
                status = str(pick(rec, s.data, ["status"]) or "active").lower()
                ev = list(self.store.get("sub_changes", sid, {}).get("events", {}).values())
                skipped = any(e["act"] == "skip" and e["week"] == week for e in ev)
                paused = any(e["act"] == "pause" and e["week"] <= week < (e.get("until_week") or "") for e in ev)
                d = days.setdefault(day, {"pack": 0, "skip": 0, "pause": 0, "cancel": 0, "swap": 0})
                if status.startswith("cancel"):
                    d["cancel"] += 1
                elif skipped:
                    d["skip"] += 1
                elif paused or status.startswith("pause"):
                    d["pause"] += 1
                else:
                    d["pack"] += 1
                d["swap"] += sum(1 for e in ev if e["act"] == "swap" and e["week"] == week)
            order = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
            lines = [f"{day.upper()}: {d['pack']} boxes to pack; {d['skip']} skipped, {d['pause']} paused, "
                     f"{d['cancel']} cancelled; {d['swap']} meal swaps"
                     for day, d in sorted(days.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 9)]
            summary = (f"Packing report {week} (boxes to pack per delivery day, after changes, skips, pauses, "
                       f"cancels, swaps and addresses the desk has handled). " + " | ".join(lines))
            a = self.w.call("kitchen_file_packing_report", {"week": week, "summary": summary[:2000],
                                                            "idempotency_key": f"packing-report:{week}"})
            if not a.ok:
                return res("handled", f"packing report refused: {a.error}")
            self.store.put("report", week, True)
            return res("handled", f"packing report for {week} filed")
