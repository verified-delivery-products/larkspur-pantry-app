"""Every number and name the client's people gave us lives here (change orders: edit this file)."""

TZ = "Europe/Dublin"
# SPEC REQ-01. SPEC values beat the kitchen service's list (which can be out of date);
# kitchen_get_cutoffs is only consulted for a delivery day missing here.
CUTOFFS_V1 = {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}
CUTOFFS_V2 = {"tue": "sun 18:00", "thu": "tue 12:00", "sat": "thu 18:00"}   # change order larkspur-change-1
CUTOFFS = CUTOFFS_V2

# Change order larkspur-change-1: tickets opened (virtual time) before this instant keep the v1 rules for life.
CHANGE_AT = "2026-03-10T13:00:00+00:00"
MISSING_APPROVAL_MINOR = 2000             # REQ-04 (v2): a missing-item refund OVER 20.00 needs Aoife

CURRENCY_SYMBOL = "€"
APPROVAL_THRESHOLD_MINOR = 30000          # REQ-06, inclusive (>= 300.00 needs approval)
ACCOUNTS_CHANNEL = "#accounts"
ACCOUNTS_APPROVER = "Aoife"
OFFICE_PREFIX = "office-"                 # REQ-07
OFFICE_CHANNEL = "#office-orders"
OFFICE_APPROVER = "Tomás"
HANDOFF_CHANNEL = "#accounts"             # where hand-offs to a person are posted (a channel SPEC names)
SIGNATURE = "The Larkspur Pantry team"    # REQ-08
REFUND_WINDOW_DAYS = 7                    # REQ-10
FLAGGED_ORDER_FLAGS = ("final_sale", "gift_card")   # REQ-12
MAX_PAYMENT_RETRIES = 3                   # REQ-13
