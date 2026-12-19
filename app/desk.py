"""The box-desk: routes deliveries, keeps progress in the store, makes every side effect once."""
from datetime import timedelta
from decimal import Decimal
import hashlib

from . import config, textparse, timeutil, worldio
from .cases import Case
from .records import Ticket, Subscription, Payment, cents
from .replies import compose, money, summary_of


def _h(s):
    return hashlib.sha1((s or "").encode("utf-8")).hexdigest()[:12]


def _result(status, summary):
    return {"status": status, "summary": summary}


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self.version = version
        self.world = world
        self.store = store
        self._log = log
        self.llm = llm  # never needed: every rule is deterministic

    # ------------------------------------------------------------------ plumbing
    def log(self, event, **fields):
        if self._log:
            try:
                self._log(event, **fields)
            except Exception:
                pass

    def w(self, tool, args):
        return worldio.call(self.world, tool, args)

    def lock(self, name):
        return self.store.named_lock(name)

    # ------------------------------------------------------------------ entry
    def handle(self, delivery):
        delivery = delivery if isinstance(delivery, dict) else {}
        kind = str(delivery.get("kind") or "")
        payload = delivery.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        now = timeutil.parse_dt(delivery.get("virtual_now"))
        self.log("delivery", request_id=delivery.get("request_id"), kind=kind)
        if kind.startswith("schedule."):
            return self.schedule(kind, payload, now)
        if kind == "refund.settled" or kind.startswith("refund."):
            return self.settled(payload)
        if kind == "approval.decided" or kind.startswith("approval."):
            return self.approval(payload, now)
        tid = self._ticket_id(kind, payload)
        text = self._payload_text(payload)
        if tid or text:
            return self.ticket(tid, text, payload, now)
        if payload.get("approval_id"):
            return self.approval(payload, now)
        return _result("rejected", "nothing to act on in this delivery")

    @staticmethod
    def _ticket_id(kind, payload):
        for k in ("ticket_id", "ticketId", "ticket"):
            v = payload.get(k)
            if isinstance(v, dict):
                v = v.get("id") or v.get("ticket_id")
            if v not in (None, ""):
                return str(v)
        if kind.startswith("ticket") and payload.get("id") not in (None, ""):
            return str(payload["id"])
        return None

    @staticmethod
    def _payload_text(payload):
        for k in ("text", "message", "body", "content"):
            if isinstance(payload.get(k), str) and payload[k].strip():
                return payload[k]
        t = payload.get("ticket")
        if isinstance(t, dict):
            for k in ("text", "message", "body"):
                if isinstance(t.get(k), str) and t[k].strip():
                    return t[k]
        return ""

    # ------------------------------------------------------------------ tickets
    def ticket(self, tid, ptext, payload, now):
        if not tid:
            self.store.put("unrouted", _h(ptext), {"text": ptext[:500]})
            return _result("handled", "customer message without a ticket id: recorded for a person")
        with self.lock("ticket:%s" % tid):
            st = self.store.get("ticket", tid) or {}
            ans = self.w("helpdesk_get_ticket", {"ticket_id": tid})
            if ans.ok:
                t = Ticket(ans.response)
                t.id = t.id or tid
            elif ans.not_found and ptext:
                t = Ticket({"ticket_id": tid})
                t.customer = payload.get("customer") or payload.get("customer_id")
                t.order_id = payload.get("order_id")
            elif ans.not_found or not ptext:
                return _result("rejected", "ticket %s not found: no changes" % tid)
            else:
                return _result("rejected", "ticket %s unreadable (%s)" % (tid, ans.error))
            if not t.text:
                t.text = ptext
            if not t.order_id:
                t.order_id = payload.get("order_id") and str(payload.get("order_id"))
            if t.merged_into:
                return _result("handled", "ticket %s is merged into %s: nothing to do" % (tid, t.merged_into))
            sig = _h(t.text)
            if st.get("sig") == sig:
                phase = st.get("phase")
                if phase == "done":
                    return st.get("result") or _result("handled", "already handled")
                if phase == "awaiting_approval":
                    return _result("deferred", "waiting for approval %s" % st.get("approval_id"))
            else:
                st = {"sig": sig, "gen": int(st.get("gen", 0)) + (1 if st else 0), "phase": "new", "steps": {}}
            if "rules" not in st:  # the rule set is fixed when the record is first seen (change order)
                st["rules"] = config.rules_for(timeutil.parse_dt(t.created) or now)
            case = Case(self, t, payload, now, st["rules"])
            if st["phase"] == "new":
                first = case.find_first_duplicate()
                if first:
                    m = self.w("helpdesk_merge", {"ticket_id": tid, "into_ticket_id": first,
                                                  "idempotency_key": "merge:%s:%s" % (tid, first)})
                    st["phase"] = "done"
                    st["result"] = _result("handled", "duplicate of %s: merged, no second action" % first
                                           if m.ok else "duplicate of %s: merge refused (%s), left alone"
                                           % (first, m.error))
                    self.store.put("ticket", tid, st)
                    return st["result"]
                st["plan"] = case.decide()
                if st["plan"].get("safety"):  # no team-chat channel is named for the kitchen: keep a record
                    self.store.put("safety", tid, {"order_id": st["plan"].get("order_id"), "text": t.text[:500]})
                st["phase"] = "planned"
                self.store.put("ticket", tid, st)
            plan = st["plan"]
            need = plan.get("approval")
            if need and st["phase"] == "planned":
                return self._request_approval(tid, st, plan, need)
            if st["phase"] == "awaiting_approval":
                return _result("deferred", "waiting for approval %s" % st.get("approval_id"))
            return self.complete(tid, st)

    def _request_approval(self, tid, st, plan, need):
        key = "approval:%s:%s" % (tid, st["sig"][:8])
        ans = self.w("teamchat_request_approval", {
            "channel": need["channel"], "subject": tid, "amount": int(plan.get("money_cents", 0)),
            "reason": need["reason"][:1900], "idempotency_key": key})
        aid = ans.get("approval_id", "id") if ans.ok else None
        if aid is None and ans.ok and isinstance(ans.response, dict):
            inner = ans.response.get("approval")
            aid = inner.get("id") or inner.get("approval_id") if isinstance(inner, dict) else None
        if not ans.ok or aid is None:
            # the world refused the request (e.g. channel_unknown): record the hand-off, still answer the customer
            plan["actions"] = [a for a in plan["actions"] if a["type"] == "handoff"]
            plan["handoffs"].append("approval could not be requested: %s" % (ans.error or "no approval id"))
            plan["approval"] = None
            st["phase"] = "planned"
            self.store.put("ticket", tid, st)
            self.log("approval_refused", ticket=tid, error=ans.error)
            return self.complete(tid, st)
        aid = str(aid)
        st["approval_id"] = aid
        st["phase"] = "awaiting_approval"
        self.store.put("approval", aid, {"ticket": tid, "subject": tid, "sig": st["sig"]})
        self.store.put("approval_subject", tid, aid)
        self.store.put("ticket", tid, st)
        # R13: an office ticket waits as pending; R10: an ordinary one is with a person (open) while approval is out
        wait = "pending" if str(plan.get("customer") or "").lower().startswith(config.OFFICE_PREFIX) else "open"
        r = self.w("helpdesk_set_status", {"ticket_id": tid, "status": wait,
                                           "idempotency_key": "status:%s:%s:%s" % (tid, st["sig"][:8], wait)})
        st.setdefault("steps", {})["wait_status"] = {"done": True, "ok": r.ok}
        self.store.put("ticket", tid, st)
        return _result("deferred", "approval %s requested in %s" % (aid, need["channel"]))

    # ------------------------------------------------------------------ executing a plan
    def complete(self, tid, st):
        plan = st["plan"]
        for act in plan["actions"]:
            self._run_action(tid, st, act)
        status = st.get("final_status")
        if "reply_text" not in st:
            text, status = compose(plan, st["steps"], st.get("decision"))
            st["reply_text"], st["final_status"] = text, status
            self.store.put("ticket", tid, st)
        status = st["final_status"]
        sig8 = st["sig"][:8]
        steps = st["steps"]
        if not steps.get("reply", {}).get("done"):
            r = self.w("helpdesk_reply", {"ticket_id": tid, "text": st["reply_text"],
                                          "idempotency_key": "reply:%s:%s" % (tid, sig8)})
            steps["reply"] = {"done": True, "ok": r.ok, "err": r.error}
            self.store.put("ticket", tid, st)
        if not steps.get("status", {}).get("done"):
            r = self.w("helpdesk_set_status", {"ticket_id": tid, "status": status,
                                               "idempotency_key": "status:%s:%s:%s" % (tid, sig8, status)})
            steps["status"] = {"done": True, "ok": r.ok, "err": r.error}
        st["phase"] = "done"
        st["result"] = _result("handled", summary_of(plan, steps, st.get("decision")))
        self.store.put("ticket", tid, st)
        self.log("ticket_done", ticket=tid, result=st["result"]["summary"])
        return st["result"]

    def _run_action(self, tid, st, act):
        steps = st["steps"]
        if steps.get(act["id"], {}).get("done") or st.get("decision") == "rejected":
            return
        typ = act["type"]
        if typ in ("refund", "credit"):
            self._pay(tid, st, act)
            return
        if typ == "handoff":
            steps[act["id"]] = {"done": True, "ok": False, "handoff": True}
            return
        if typ == "defer":  # a change for the following week: kept on record, no change to this week's box
            self.store.put("deferred", act["key"], {k: act.get(k) for k in ("order_id", "address", "week")})
            steps[act["id"]] = {"done": True, "ok": True}
            self.store.put("ticket", tid, st)
            return
        tools = {
            "skip": ("subscription_skip", {"subscription_id": act.get("sub"), "week": act.get("week")}),
            "pause": ("subscription_pause", {"subscription_id": act.get("sub"), "until_week": act.get("week")}),
            "cancel": ("subscription_cancel", {"subscription_id": act.get("sub")}),
            "swap": ("subscription_swap", {"subscription_id": act.get("sub"), "meal": act.get("meal")}),
            "address": ("orders_update_address", {"order_id": act.get("order_id"), "address": act.get("address")}),
        }
        tool, args = tools[typ]
        args = dict(args, idempotency_key=act["key"])
        r = self.w(tool, args)
        ok = r.ok or "already" in (r.error or "")
        steps[act["id"]] = {"done": True, "ok": ok, "err": r.error}
        self.store.put("ticket", tid, st)

    def _pay(self, tid, st, act):
        steps = st["steps"]
        oid, kind = act["order_id"], act["type"]
        tool = "payments_refund" if kind == "refund" else "payments_issue_credit"
        with self.lock("order:%s" % oid):
            step = steps.setdefault(act["id"], {})
            lines = [l for l in act["lines"] if not self.store.get("paid", "%s|%s|%s" % (oid, kind, l["key"]))]
            if not lines:
                step.update(done=True, ok=True, already=True, cents=0)
                self.store.put("ticket", tid, st)
                return
            total = sum(l["cents"] for l in lines)
            pa = self.w("payments_get", {"order_id": oid})
            if not pa.ok:
                step.update(done=True, ok=False, err=pa.error)
                self.store.put("ticket", tid, st)
                return
            pay = Payment(pa.response)
            current = pay.refunded if kind == "refund" else pay.credited
            applied = bool(step.get("started")) and current >= step.get("pre", 0) + total
            if not applied:
                if not step.get("started"):
                    step["started"], step["pre"] = True, current
                    self.store.put("ticket", tid, st)
                if pay.remaining is not None and total > pay.remaining:
                    step.update(done=True, ok=False, err="exceeds_remaining")
                    self.store.put("ticket", tid, st)
                    return
                key = "%s:%s:%s:%d" % (kind, oid, "+".join(sorted(l["key"] for l in lines)), total)
                r = None
                for attempt in range(3):
                    try:
                        r = self.w(tool, {"order_id": oid, "amount": int(total), "reason": act["reason"][:1900],
                                          "idempotency_key": key})
                        break
                    except worldio.Outage:
                        if attempt == 2:
                            raise
                        # R12: before any retry, see whether the money already moved
                        again = Payment(self.w("payments_get", {"order_id": oid}).response)
                        now_amt = again.refunded if kind == "refund" else again.credited
                        if now_amt >= step["pre"] + total:
                            break
                if r is not None and not r.ok:
                    step.update(done=True, ok=False, err=r.error)
                    self.store.put("ticket", tid, st)
                    return
            for l in lines:
                self.store.put("paid", "%s|%s|%s" % (oid, kind, l["key"]), {"ticket": tid, "cents": l["cents"]})
            step.update(done=True, ok=True, cents=total, names=[l["name"] for l in lines],
                        already=False)
            self.store.put("ticket", tid, st)

    # ------------------------------------------------------------------ approvals
    def approval(self, payload, now):
        info = payload.get("approval") if isinstance(payload.get("approval"), dict) else {}
        aid = payload.get("approval_id") or info.get("approval_id") or info.get("id") or payload.get("id")
        subject = payload.get("subject") or info.get("subject")
        rec = self.store.get("approval", str(aid)) if aid else None
        if rec is None and not aid and subject:
            found = self.store.get("approval_subject", str(subject))
            if found:
                aid, rec = found, self.store.get("approval", found)
        if not rec:
            return _result("rejected", "no matching approval request: nothing done")
        if subject and str(subject) != rec.get("subject"):
            return _result("rejected", "approval subject does not match: nothing done")
        aid = str(aid)
        decision = None
        for src in (payload, info):
            for k in ("decision", "outcome", "result", "verdict", "status", "state", "approved"):
                if k in src:
                    decision = textparse.decision_word(src[k])
                    if decision:
                        break
            if decision:
                break
        if not decision:
            got = self.w("teamchat_get_approval", {"approval_id": aid})
            if got.ok:
                decision = textparse.decision_word(got.get("status", "decision", "state"))
        if not decision:
            return _result("handled", "approval %s has no explicit decision yet: nothing done" % aid)
        tid = rec["ticket"]
        with self.lock("ticket:%s" % tid):
            st = self.store.get("ticket", tid) or {}
            if st.get("approval_id") != aid or st.get("sig") != rec.get("sig"):
                return _result("handled", "approval %s is not the current one for ticket %s: ignored" % (aid, tid))
            if st.get("decision") and st.get("phase") == "done":
                return _result("handled", "approval %s already processed (%s): no repeat" % (aid, st["decision"]))
            if not st.get("decision"):
                st["decision"] = decision
            decision = st["decision"]  # a re-sent decision resumes work an outage cut short
            st["phase"] = "in_progress"
            st["plan"]["approval"] = None
            self.store.put("ticket", tid, st)
            res = self.complete(tid, st)
        return _result("handled", "approval %s %s: %s" % (aid, decision, res["summary"]))

    # ------------------------------------------------------------------ webhooks and schedules
    def settled(self, payload):
        rid = payload.get("refund_id") or payload.get("id")
        oid = payload.get("order_id")
        key = str(rid) if rid else "%s|%s" % (oid, payload.get("amount"))
        inserted, _ = self.store.put_if_absent("settled", key, {
            "order_id": oid, "amount": payload.get("amount"), "status": payload.get("status", "settled")})
        return _result("handled", "refund %s settled: recorded, nothing to refund" % key if inserted
                       else "refund %s settlement already recorded" % key)

    def schedule(self, kind, payload, now):
        if kind != config.PACKING_REPORT_JOB:
            return _result("handled", "nothing to do for %s" % kind)
        d = None
        if now is not None:
            d = timeutil.local(now).date()
        elif payload.get("date"):
            dt = timeutil.parse_dt(payload["date"])
            d = timeutil.local(dt).date() if dt else None
        if d is None:
            return _result("rejected", "packing report needs the world's date")
        week = timeutil.week_label(d)
        with self.lock("report:%s" % week):
            done = self.store.get("report", week)
            if done and done.get("done"):
                return _result("handled", "packing report for %s already filed" % week)
            ids = list(self.store.get("subs", "ids") or [])
            for sid in payload.get("subscription_ids") or []:
                if str(sid) not in ids:
                    ids.append(str(sid))
            summary = self._report_text(week, d, ids[:config.MAX_SUBSCRIPTIONS_IN_REPORT])
            r = self.w("kitchen_file_packing_report", {"week": week, "summary": summary[:1990],
                                                       "idempotency_key": "packing-report:%s" % week})
            if not r.ok:
                return _result("handled", "packing report for %s refused (%s): left for a person" % (week, r.error))
            self.store.put("report", week, {"done": True})
            return _result("handled", "packing report for %s filed" % week)

    def _report_text(self, week, d, ids):
        cutoffs = config.CUTOFFS
        days = {k: {"active": 0, "skipped": 0, "paused": 0, "cancelled": 0, "swaps": 0, "allergens": set()}
                for k in cutoffs}
        read = 0
        for sid in ids:
            ans = self.w("orders_get_subscription", {"subscription_id": sid})
            if not ans.ok:
                continue
            sub = Subscription(ans.response)
            key = timeutil.day_key(sub.day or "")
            if key is None:
                continue
            read += 1
            b = days[key]
            if sub.status.startswith("cancel"):
                b["cancelled"] += 1
            elif sub.status.startswith("pause"):
                b["paused"] += 1
            elif week in sub.skipped or sub.status.startswith("skip"):
                b["skipped"] += 1
            else:
                b["active"] += 1
            b["swaps"] += sub.swap_count
            b["allergens"].update(sub.allergens)
        lines = ["Packing report %s (week of %s)." % (week, timeutil.week_monday(*d.isocalendar()[:2]).isoformat())]
        if not read:
            lines.append("No subscription records could be read for this report, so no counts are given.")
        for k, b in days.items():
            lines.append("%s box (cutoff %s Irish time): active %d, skipped %d, paused %d, cancelled %d, swaps %d, "
                         "allergens: %s." % (k.upper(), cutoffs[k], b["active"], b["skipped"], b["paused"],
                                              b["cancelled"], b["swaps"], ", ".join(sorted(b["allergens"])) or "none"))
        return "\n".join(lines)
