"""
infoblox_network_export.py - email the full Infoblox network exports (UDN, ODN, ADMS) as one zip.

What it does
  Leonard's daily job (Infoblox_TufinAPI.sh, ~18:30 on Tufin prod) already downloads the FULL
  Infoblox network table for UDN, ODN and ADMS - every field, every EA- attribute - and leaves
  UDN_Networks.csv / ODN_Networks.csv / ADMS_Networks.csv in its folder. This script only READS
  those files, zips them and emails the zip. It never calls the Infoblox API with credentials and
  never changes Leonard's files or job.

Modes (one run = one action; schedule "--send" with cron when ready)
  py infoblox_network_export.py --check    DRY RUN: checks the source files (present, fresh, row
                                           counts), checks Infoblox is reachable (HTTPS only, no
                                           login), builds the zip locally. Sends nothing.
  py infoblox_network_export.py --test     ONE-TIME TEST: same checks, then emails the zip to
                                           TEST_RECIPIENTS only (you).
  py infoblox_network_export.py --send     LIVE: emails the zip to RECIPIENTS (tenableadmins@pge.com).
                                           Refuses if RECIPIENTS is empty/TBD. If a file is missing or stale it
                                           does NOT send to RECIPIENTS - it alerts TEST_RECIPIENTS.

  --source <folder>   read the CSVs from another folder, e.g. on your laptop:
                      py infoblox_network_export.py --check --source "%USERPROFILE%\\Downloads\\InfobloxCSVs"
  --max-age <hours>   how old a source file may be before it counts as stale (default 26)

Exit code 0 = OK, 1 = something failed (useful for cron / monitoring).
Setup: nothing to install - standard library only. Runs on Python 3.6+ (Tufin server is 3.6).
Cron (weekly, Monday 6:15 AM server time, per Evan 11/30 - uses Sunday's 18:30 export):
  15 6 * * 1 python3 /opt/PGE/scripts/Infoblox_TrustLevels/infoblox_network_export.py --send >> /opt/PGE/scripts/Infoblox_TrustLevels/infoblox_network_export.log 2>&1
"""
import argparse
import os
import smtplib
import socket
import ssl
import sys
import time
import zipfile
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

# ============================== CONFIG ==============================
SOURCE_DIR      = "/opt/PGE/scripts/Infoblox_TrustLevels"      # where Leonard's job leaves the CSVs
SOURCE_FILES    = ["UDN_Networks.csv", "ODN_Networks.csv", "ADMS_Networks.csv"]
OUTPUT_DIR      = None            # where the zip is written; None = an "infoblox_export" folder next to this script
MAX_AGE_HOURS   = 26              # older than this = Leonard's job probably did not run
MAX_ZIP_MB      = 20              # don't try to email anything bigger

# Infoblox grids, only used for the reachability check (HTTPS, no credentials)
INFOBLOX_GRIDS  = {"UDN": "10.210.0.32", "ODN": "10.128.1.31", "ADMS": "10.146.4.14"}

SMTP_HOST       = "mailhost.comp.pge.com"   # same relay Leonard's server scripts use
SMTP_PORT       = 25
SENDER          = "h2pr@pge.com"            # must be a real CorpID@pge.com
TEST_RECIPIENTS = ["h2pr@pge.com"]
RECIPIENTS      = ["tenableadmins@pge.com"] # Evan Coakley's team (confirmed 11/30), weekly on Mondays
CC              = []
SUBJECT         = "Infoblox network export (UDN, ODN, ADMS) - {date}"
# ====================================================================


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def check_files(source_dir, max_age_hours):
    """Return (list of file info dicts, list of problems)."""
    infos, problems = [], []
    now = time.time()
    for name in SOURCE_FILES:
        path = os.path.join(source_dir, name)
        if not os.path.isfile(path):
            problems.append("%s: missing in %s" % (name, source_dir))
            continue
        st = os.stat(path)
        age_h = (now - st.st_mtime) / 3600.0
        with open(path, "rb") as f:
            rows = max(sum(1 for _ in f) - 1, 0)      # minus the header row
        info = {"name": name, "path": path, "rows": rows, "mb": st.st_size / 1048576.0,
                "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "age_h": age_h}
        infos.append(info)
        if rows == 0:
            problems.append("%s: no data rows" % name)
        if age_h > max_age_hours:
            problems.append("%s: last updated %s (%.0f h ago) - Leonard's job may not have run"
                            % (name, info["modified"], age_h))
    return infos, problems


def check_infoblox():
    """HTTPS reachability only. A 401 means the WAPI answered (it just wants a login) = reachable."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                   # Infoblox uses an internal cert; we send no data
    results = {}
    for env, ip in INFOBLOX_GRIDS.items():
        url = "https://%s/wapi/v2.2/?_schema" % ip
        try:
            urlopen(url, timeout=10, context=ctx)
            results[env] = "reachable"
        except HTTPError as e:
            results[env] = "reachable (HTTP %s, login required - expected)" % e.code
        except (URLError, socket.timeout, OSError) as e:
            reason = getattr(e, "reason", e)
            results[env] = "NOT reachable (%s)" % reason
    return results


def build_zip(infos, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    zpath = os.path.join(out_dir, "Infoblox_Networks_%s.zip" % datetime.now().strftime("%Y%m%d"))
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for i in infos:
            z.write(i["path"], arcname=i["name"])
    return zpath


def summary_text(infos, problems, reach):
    lines = ["Infoblox network export (full table, all fields and EA- attributes).", ""]
    for i in infos:
        lines.append("  %-18s %8d rows  %6.1f MB  updated %s" % (i["name"], i["rows"], i["mb"], i["modified"]))
    if reach:
        lines += ["", "Infoblox reachability:"] + ["  %-5s %s" % (k, v) for k, v in reach.items()]
    if problems:
        lines += ["", "PROBLEMS:"] + ["  - " + p for p in problems]
    lines += ["", "Source: daily Infoblox export on Tufin prod (Infoblox_TufinAPI.sh).",
              "Automated message - reply to %s with questions." % SENDER]
    return "\n".join(lines)


def send_mail(to, cc, subject, body, attachment=None):
    msg = MIMEMultipart()
    msg["From"], msg["To"], msg["Subject"] = SENDER, ", ".join(to), subject
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg.attach(MIMEText(body, "plain"))
    if attachment:
        with open(attachment, "rb") as f:
            part = MIMEApplication(f.read(), Name=os.path.basename(attachment))
        part["Content-Disposition"] = 'attachment; filename="%s"' % os.path.basename(attachment)
        msg.attach(part)
    s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=60)
    try:
        s.sendmail(SENDER, to + cc, msg.as_string())
    finally:
        s.quit()


def main():
    ap = argparse.ArgumentParser(description="Zip and email the full Infoblox network exports.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="dry run: check files + Infoblox, build zip, send nothing")
    mode.add_argument("--test", action="store_true", help="one-time test: email the zip to TEST_RECIPIENTS only")
    mode.add_argument("--send", action="store_true", help="live: email the zip to RECIPIENTS")
    ap.add_argument("--source", default=SOURCE_DIR, help="folder with the CSVs (default: %s)" % SOURCE_DIR)
    ap.add_argument("--max-age", type=float, default=MAX_AGE_HOURS, help="hours before a file counts as stale")
    a = ap.parse_args()
    mode_name = "CHECK (dry run)" if a.check else "TEST" if a.test else "SEND (live)"
    log("Mode: %s | source: %s" % (mode_name, a.source))

    if a.send and (not RECIPIENTS or any("TBD" in r for r in RECIPIENTS)):
        log("RECIPIENTS is still TBD - fill it in before using --send. Nothing sent.")
        return 1

    infos, problems = check_files(a.source, a.max_age)
    for i in infos:
        log("  %-18s %8d rows  %6.1f MB  updated %s" % (i["name"], i["rows"], i["mb"], i["modified"]))
    reach = check_infoblox()
    for env, r in reach.items():
        log("  Infoblox %-5s %s" % (env, r))
    for p in problems:
        log("  PROBLEM: " + p)

    if not infos:
        log("No source files found - nothing to zip.")
        if a.send:
            send_mail(TEST_RECIPIENTS, [], "FAILED: Infoblox network export - no files",
                      summary_text(infos, problems, reach))
            log("Alert sent to %s" % ", ".join(TEST_RECIPIENTS))
        return 1

    out_dir = OUTPUT_DIR or os.path.join(os.path.dirname(os.path.abspath(__file__)), "infoblox_export")
    zpath = build_zip(infos, out_dir)
    zmb = os.path.getsize(zpath) / 1048576.0
    log("Zip: %s (%.1f MB)" % (zpath, zmb))
    if zmb > MAX_ZIP_MB:
        problems.append("zip is %.1f MB, over the %d MB email limit" % (zmb, MAX_ZIP_MB))
        log("  PROBLEM: " + problems[-1])

    subject = SUBJECT.format(date=datetime.now().strftime("%Y-%m-%d"))
    body = summary_text(infos, problems, reach)

    if a.check:
        log("Would send to: %s%s" % (", ".join(RECIPIENTS), (" | cc " + ", ".join(CC)) if CC else ""))
        log("Dry run complete - nothing sent.")
        return 1 if problems else 0

    if a.test:
        too_big = zmb > MAX_ZIP_MB
        send_mail(TEST_RECIPIENTS, [], "[TEST] " + subject, body, None if too_big else zpath)
        log("Test email sent to %s%s" % (", ".join(TEST_RECIPIENTS), " (no attachment - too big)" if too_big else ""))
        return 1 if problems else 0

    # --send
    if problems:
        send_mail(TEST_RECIPIENTS, [], "NOT SENT: " + subject, body)
        log("Problems found - NOT sent to %s. Alert sent to %s" % (", ".join(RECIPIENTS), ", ".join(TEST_RECIPIENTS)))
        return 1
    send_mail(RECIPIENTS, CC, subject, body, zpath)
    log("Sent to %s%s" % (", ".join(RECIPIENTS), (" | cc " + ", ".join(CC)) if CC else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:                            # last-resort: never die silently under cron
        log("ERROR: %s: %s" % (type(e).__name__, e))
        sys.exit(1)
