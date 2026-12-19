"""Customer replies: short, warm, signed (R8). Only things that really happened are said as done."""
from decimal import Decimal

from . import config


def money(cents):
    return str((Decimal(int(cents)) / 100).quantize(Decimal("0.01")))


def _names(names):
    names = [n for n in names if n]
    if not names:
        return "the item"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def compose(plan, steps, decision=None):
    """-> (reply text, ticket status)."""
    sign = "\n\n" + config.SIGNATURE
    if decision == "rejected":
        return ("Hi,\n\nThanks for your patience. After checking, we aren't able to go ahead with this one, so "
                "nothing has been changed on your account. If you'd like to talk it through, just reply here."
                + sign, "solved")
    lines = list(plan.get("notes", []))
    hand = bool(plan.get("handoffs"))
    asks = list(plan.get("asks", []))
    for act in plan["actions"]:
        step = steps.get(act["id"], {})
        typ = act["type"]
        if typ == "handoff":
            hand = True
            if act.get("text"):
                lines.append(act["text"])
        elif step.get("ok"):
            if typ in ("refund", "credit"):
                if step.get("already"):
                    lines.append("That has already been %s, so there's nothing more to pay."
                                 % ("refunded" if typ == "refund" else "credited"))
                elif typ == "refund":
                    lines.append("We've refunded %s to your card for %s. It can take a few days to show up."
                                 % (money(step["cents"]), _names(step.get("names", []))))
                else:
                    lines.append("We've added %s in store credit to your account for %s."
                                 % (money(step["cents"]), _names(step.get("names", []))))
            else:
                lines.append(act.get("ok_text") or "Done.")
        else:
            hand = True
            lines.append(act.get("fail_text") or "We couldn't complete one part of this automatically.")
    if hand:
        lines.append("A member of our team is looking at the rest and will come back to you." if
                     (lines or asks) else "Thanks for getting in touch. A member of our team is reviewing this and "
                                          "will come back to you.")
    lines.extend(asks)
    if not lines:
        lines.append("Thanks for getting in touch.")
    status = "open" if hand else ("pending" if asks else "solved")
    return "Hi,\n\n" + " ".join(lines) + sign, status


def summary_of(plan, steps, decision=None):
    if decision == "rejected":
        return "approval rejected: nothing changed, customer told"
    bits = []
    for act in plan["actions"]:
        step = steps.get(act["id"], {})
        if act["type"] == "handoff":
            bits.append("handed to a person")
        elif step.get("ok"):
            if act["type"] in ("refund", "credit"):
                bits.append("%s %s" % (act["type"], money(step.get("cents", 0))) if not step.get("already")
                            else "%s already paid" % act["type"])
            else:
                bits.append(act["type"] + " done")
        else:
            bits.append("%s not done (%s)" % (act["type"], step.get("err") or "refused"))
    if plan.get("asks"):
        bits.append("asked the customer")
    if plan.get("handoffs"):
        bits.append("handed to a person: " + "; ".join(plan["handoffs"])[:150])
    if plan.get("notes") and not bits:
        bits.append("customer informed")
    return ", ".join(bits) or "replied"
