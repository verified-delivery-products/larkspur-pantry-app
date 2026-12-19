"""Every number and name the rules depend on, in one place (change orders are small edits here).

Values come from SPEC.md; the requirement that states each one is noted beside it.
"""

TZ = "Europe/Dublin"  # R1

# R1: packing cutoff of each delivery day (local time). SPEC.md wins over the kitchen service's list.
CUTOFFS = {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}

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
