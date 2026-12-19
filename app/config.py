"""Every number and name the rules depend on, in one place (change orders are small edits here).

Values come from SPEC.md; the requirement that states each one is noted beside it.
"""

TZ = "Europe/Dublin"  # R1

# Change order larkspur-change-1 arrived at this world time. A ticket/request created before it keeps the
# previous rules ("v0"); everything from then on follows the new ones ("v1"). The rule set is stored with the record.
CHANGE_AT = "2026-03-10T13:00:00+00:00"
RULES_OLD, RULES_NEW = "v0", "v1"

# R1: packing cutoff of each delivery day (local time). SPEC.md wins over the kitchen service's list.
CUTOFFS = {"tue": "sun 18:00", "thu": "tue 12:00", "sat": "thu 18:00"}
CUTOFFS_OLD = {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}
# the Thursday cutoff of 'tue 12:00' holds for boxes whose cutoff falls on/after this date (R1, effective 2026-03-10)
THU_NEW_EFFECTIVE_FROM = "2026-03-10"

# R4: a missing-item refund above this (cents) needs Aoife's approval in #accounts
MISSING_APPROVAL_OVER_CENTS = 2000
ACCOUNTS_CHANNEL = "#accounts"
ACCOUNTS_APPROVER = "Aoife"

# R2: a request at (or after) the exact cutoff minute is late and applies to the following week's box.
CUTOFF_MINUTE_IS_LATE = True
LATE_APPLIES_TO_WEEKS_LATER = 1

# R9: problems must be reported within this many days of delivered_at (order tz); outside -> a person.
REPORT_WINDOW_DAYS = 7

# R10: without approval the desk may pay at most this many units (one item's meal price).
AUTO_MAX_UNITS = 1
# R10: channel for approvals of ordinary customers: nobody named one; the only team chat channel the client named
# is used as the default (None would hand the ticket to a person instead).
DEFAULT_APPROVAL_CHANNEL = "#office-orders"

# R7: office customers need Tomás's approval in #office-orders
OFFICE_PREFIX = "office-"
OFFICE_CHANNEL = "#office-orders"
OFFICE_APPROVER = "Tomás"

# R8
SIGNATURE = "The Larkspur Pantry team"

# R14
PACKING_REPORT_JOB = "schedule.packing_report"
MAX_SUBSCRIPTIONS_IN_REPORT = 200

# Safety limits for parsing
MAX_SKIP_WEEKS = 4
MAX_DUPLICATE_CANDIDATES = 4


def rules_for(when):
    """Rule set for a record opened at `when` (aware datetime or None -> the new rules)."""
    from datetime import datetime
    if when is not None and when < datetime.fromisoformat(CHANGE_AT):
        return RULES_OLD
    return RULES_NEW
