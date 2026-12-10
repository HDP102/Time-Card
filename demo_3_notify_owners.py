"""
demo_3_notify_owners.py - TEST run of notify_rule_owners.py: one real owner email,
sent only to you.

Builds the owner groups from the configured rule spreadsheet (EXCEL_PATH), then sends
ONE sample owner's email (with the Excel attachment and Decision dropdown) to you.
Teams cards are off. Logs go to the demo folder, not the real notifications.csv.

    py demo_3_notify_owners.py              one sample owner
    py demo_3_notify_owners.py S1KO         a specific owner's email (CorpID)
    py demo_3_notify_owners.py --preview    no email at all, console only
    py demo_3_notify_owners.py --file X.xlsx   use another sheet in SharedData

Rule sheet: the script's EXCEL_PATH if that file exists, otherwise JD4M_Rules.xlsx
(the APP-3412 / APP-3395 rule-detail sheet).

Output: the email in your inbox; log in Demo\\demo_output\\3_notify_owners\\
"""
import sys

import demo_common as d

d.banner("3. Notify rule owners (test email to you)")
n = d.load("Notify", "notify_rule_owners")
out = d.out_dir("3_notify_owners")

args = sys.argv[1:]
sheet = args[args.index("--file") + 1] if "--file" in args else None
if sheet:
    args.remove("--file"); args.remove(sheet)
elif not n.data_path(n.EXCEL_PATH).exists():
    sheet = "JD4M_Rules.xlsx"
if sheet:
    n.EXCEL_PATH = sheet
print(f"   Rule sheet: {n.data_path(n.EXCEL_PATH)}\n")

who = [a.upper() for a in args if not a.startswith("-")]
n.RUN_MODE = "notify"
n.NOTIFY_EMAIL = True
n.NOTIFY_TEAMS = False
n.TEST_MODE = True            # the script itself sends test emails to SENDER_EMAIL
n.SENDER_EMAIL = d.ME
n.TEST_LIMIT = 1
n.RESPONSE_METHOD = "attachment"   # Excel attachment with the Decision dropdown (no SharePoint link needed)
n.DRY_RUN = "--preview" in sys.argv
n.LOGS_DIR = str(out)
n.RESPONSES_DIR = str(out / "responses")
if who:
    n.NOTIFY_ONLY = who

n.main()
d.show("run log", out)
