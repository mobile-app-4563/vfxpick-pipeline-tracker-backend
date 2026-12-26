# Fixed departments for the restructured VFXPick pipeline.
DEPARTMENTS = ["ROTO", "PAINT", "MM", "COMP"]

# Departments used for user profile/forms; extends pipeline departments.
USER_DEPARTMENTS = [*DEPARTMENTS, "Production", "Management"]

USER_ROLES = ["Admin", "Production", "Management", "Supervisor", "Team Lead", "Artist"]
USER_STATUSES = ["Active", "Disabled"]
ARTIST_LEVELS = ["Senior", "Mid", "Junior"]

# Client-facing shot status (production grid status column).
SHOT_STATUSES = [
    "Hold",
    "Approved",
    "Awaiting Approval",
    "Approved Internal",
    "Bidding",
    "Bids Received",
    "WIP",
    "Delivered",
    "Awaiting Reference",
    "Awaiting Plates",
    "Completed",
    "RTU",
    "Rough Cost Shared",
]

# "Client Status" values the Projects listing shows. "Awaiting Approval" is how
# this application stores "Waiting for approval"; both spellings are accepted.
# Compared trimmed and lower-cased.
PROJECT_LISTING_STATUSES = ["wip", "awaiting approval", "waiting for approval"]

# "Client Status" of a show that is currently active (Active Shows module).
ACTIVE_SHOW_STATUS = "wip"

# Currencies available out of the box. Users add more from the application;
# those are stored in app_option_values (see common/options_store.py).
DEFAULT_CURRENCIES = ["USD", "Euro", "INR", "GBP"]

# Supervisor / team lead review status for a shot.
SUPERVISOR_STATUSES = ["Feedback", "Approved", "Hold"]

# Artist work status for a shot.
ARTIST_STATUSES = ["YTS", "In Progress", "Awaiting QC", "WIP Completed", "Render & Upload Completed", "QC", "Additional"]

# Roles that may view/modify any department (broad access).
BROAD_ACCESS_ROLES = ["Admin", "Production", "Management"]

NOTIFICATION_TYPES = [
    "Task Assigned",
    "QC Submitted",
    "Feedback",
    "New Message",
    "Attachment Shared",
    "Status Updated",
    "System Notification",
]
