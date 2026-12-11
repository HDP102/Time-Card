"""
f5_vip_clone.py - F5 VIP IP migration, Phase 0 + Phase 1 (SecureChange REST).

Phase 0  Validate the old -> new IP mapping sheet (always runs).
Phase 1  One "Clone Server and Network Object Access Request" ticket per pair, so the
         new VIP IP gets the same firewall access as the old one. Designer/verifier and
         implementation are done by the workflow's handlers (step 2/3), not by this script.

Setup:   py -m pip install requests openpyxl truststore

Run order (lab first - the lab has real devices, so stay on dry run until ready):
  1. py f5_vip_clone.py --env lab --probe
        read-only: workflow id, its steps, and step-1 field names/types
  2. py f5_vip_clone.py --env lab --probe --ticket <id>
        read-only: dump a ticket created by hand in this workflow, to confirm the field JSON
  3. py f5_vip_clone.py --env lab --input FX-CORE-NON-PROD-IP-Addresses.xlsx
        Phase 0 + dry run: validates, writes every ticket body to f5_output/, posts nothing
  4. py f5_vip_clone.py --env lab --input ... --check-rules
        read-only (optional): counts SecureTrack rules per old IP; see ONLY_WITH_RULES
  5. py f5_vip_clone.py --env lab --input ... --live --limit 1
        one real ticket; check it in SecureChange
  6. py f5_vip_clone.py --env prod --input ... --only-with-rules           (dry run: what would be ticketed)
     py f5_vip_clone.py --env prod --input ... --only-with-rules --live --limit 20
  7. py f5_vip_clone.py --env prod --status
        status of every ticket this script created (Phase 2 only starts on Resolved ones)

Login: prompted in the terminal each run (username defaults to ticketAPI, press Enter).
State: f5_output/f5_clone_state_<env>.json. Re-runs skip pairs that already have a ticket.
"""

import argparse
import csv
import getpass
import ipaddress
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

# ----------------------------------------------------------------------------- settings
HOSTS = {
    "lab": "keeppgelabsecure.utility.pge.com",
    "prod": "keeppgesecure.utility.pge.com",
}
WORKFLOW_NAME = "CLONE SERVER IP ACCESS FOR F5 TEAM"   # Victor's copy: Design step auto-runs Designer
STEP1_NAME = "Open request"

# Step-1 field names exactly as shown in the workflow editor. Types are the Tufin defaults;
# confirm them with --probe (and --probe --ticket) before the first live run.
CLONE_FIELD = "Clone Server Access Information"
CLONE_TYPE = "clone_server_policy_request"
REASON_FIELD = ("Reason for Change - In case a parent ticket number exists, write it here.  "   # two spaces, exactly as in Tufin
                "In other case write the reason for change.")
REASON_TYPE = "text_area"
CHARGE_FIELD = "Charge Code / Order Number"
CHARGE_TYPE = "text_field"           # if --probe shows drop_down_list, change this
# Fill these three from Daniel/Tony before any --live run (the script refuses while blank).
PROJECT_NAME = "App Delivery Controller Segregation"   # from Daniel 12/11
CRQ_NUMBER = ""                      # e.g. CRQ000000123456
CHARGE_CODE = "70056403"             # from Daniel 12/11

REASON_TEXT = ("This is for the F5 project named {project} and {crq}: clone firewall access "
               "from the current VIP IP to its new VIP IP. Requested by the F5 team.")
SUBJECT_PREFIX = "F5 VIP IP change - clone"
PRIORITY = "Normal"
REQUESTER = None                     # None = the account you log in with
DEFAULT_USER = "ticketAPI"           # press Enter at the login prompt to use this

ONLY_WITH_RULES = False              # True = create tickets only for old IPs that --check-rules found in rules
SLEEP_BETWEEN_POSTS = 180          # seconds between tickets - Victor: let Designer/Panorama finish each one
VERIFY_TLS = True                    # uses the Windows cert store via truststore; set False only if that fails
OUTPUT_DIR = Path("f5_output")

# ----------------------------------------------------------------------------- helpers
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass
if not VERIFY_TLS:
    import urllib3
    urllib3.disable_warnings()


def norm(h):
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def session(env):
    print(f"SecureChange login ({env}: {HOSTS[env]})")
    user = input(f"  Username [{DEFAULT_USER}]: ").strip() or DEFAULT_USER
    pw = getpass.getpass(f"  Password for {user}: ")
    s = requests.Session()
    s.auth = (user, pw)
    s.verify = VERIFY_TLS
    s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
    return s, user


def sc_base(env):
    return f"https://{HOSTS[env]}/securechangeworkflow/api/securechange"


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


# ----------------------------------------------------------------------------- phase 0
def read_pairs(paths):
    """Read old/new IP columns by header name from one or more .xlsx/.csv files."""
    import openpyxl
    rows = []
    for p in paths:
        p = Path(p)
        if p.suffix.lower() == ".csv":
            with open(p, newline="", encoding="utf-8-sig") as f:
                table = list(csv.reader(f))
            sheet = p.name
        else:
            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            ws = next((wb[n] for n in wb.sheetnames if "mapping" in n.lower()), wb.active)
            table = [list(r) for r in ws.iter_rows(values_only=True)]
            sheet = f"{p.name}:{ws.title}"
        hdr_idx = next((i for i, r in enumerate(table[:15])
                        if {"currentipaddress", "newipaddress"} <= {norm(c) for c in r}), None)
        if hdr_idx is None:
            sys.exit(f"{sheet}: no header row with 'Current IP Address' and 'New-IP-Address'")
        hdr = [norm(c) for c in table[hdr_idx]]
        col = {k: (hdr.index(k) if k in hdr else None)
               for k in ("appid", "vipname", "currentipaddress", "newipaddress")}
        for n, r in enumerate(table[hdr_idx + 1:], start=hdr_idx + 2):
            get = lambda k: (str(r[col[k]]).strip() if col[k] is not None and col[k] < len(r)
                             and r[col[k]] is not None else "")
            old, new = get("currentipaddress"), get("newipaddress")
            if not old and not new:
                continue
            rows.append({"source": sheet, "row": n, "app_id": get("appid"),
                         "vip_name": get("vipname"), "old_ip": old, "new_ip": new})
    return rows


def validate(rows):
    """Phase 0. Returns (good, problems). Bad rows are excluded, never guessed at."""
    problems, good = [], []
    old_seen, new_seen = {}, {}
    for r in rows:
        err = []
        for k in ("old_ip", "new_ip"):
            try:
                ip = ipaddress.ip_address(r[k])
                if ip.version != 4:
                    err.append(f"{k} not IPv4")
            except ValueError:
                err.append(f"{k} invalid '{r[k]}'")
        if not err and r["old_ip"] == r["new_ip"]:
            err.append("old_ip == new_ip")
        if err:
            problems.append({**r, "problem": "; ".join(err)})
            continue
        old_seen.setdefault(r["old_ip"], []).append(r)
        new_seen.setdefault(r["new_ip"], []).append(r)
    for r in rows:
        if any(p["row"] == r["row"] and p["source"] == r["source"] for p in problems):
            continue
        olds, news = old_seen[r["old_ip"]], new_seen[r["new_ip"]]
        if len({x["new_ip"] for x in olds}) > 1:
            problems.append({**r, "problem": "old_ip mapped to more than one new_ip"})
        elif len({x["old_ip"] for x in news}) > 1:
            problems.append({**r, "problem": "new_ip used by more than one old_ip"})
        elif olds[0] is r:          # exact duplicate rows collapse to the first one
            good.append(r)
    return good, problems


# ----------------------------------------------------------------------------- phase 1
def ticket_body(p, requester):
    who = " ".join(x for x in (p["app_id"], p["vip_name"]) if x)
    comment = f"F5 VIP {who}: {p['old_ip']} to {p['new_ip']}".strip()
    fields = [
        {"@xsi.type": CLONE_TYPE, "name": CLONE_FIELD,
         "from_server": {"@type": "IP", "ip_address": p["old_ip"], "netmask": "255.255.255.255"},
         "to_servers": {"server": [{"@type": "IP", "ip_address": p["new_ip"],
                                    "netmask": "255.255.255.255"}]},
         "comment": comment},
        {"@xsi.type": REASON_TYPE, "name": REASON_FIELD, "text": REASON_TEXT.format(project=PROJECT_NAME or "XXXX", crq=CRQ_NUMBER or "CRQ-TBD") + " " + comment},
    ]
    if CHARGE_TYPE == "drop_down_list":
        fields.append({"@xsi.type": CHARGE_TYPE, "name": CHARGE_FIELD, "selection": CHARGE_CODE})
    else:
        fields.append({"@xsi.type": CHARGE_TYPE, "name": CHARGE_FIELD, "text": CHARGE_CODE})
    subject = f"{SUBJECT_PREFIX} {p['old_ip']} to {p['new_ip']} {who}"
    subject = re.sub(r"[^A-Za-z0-9 +\-_#@.:/=!^(),]", "", subject)   # SecureChange subject charset
    t = {"subject": re.sub(r"\s+", " ", subject).strip()[:250],
         "priority": PRIORITY,
         "workflow": {"name": WORKFLOW_NAME},
         "steps": {"step": [{"name": STEP1_NAME,
                             "tasks": {"task": {"fields": {"field": fields}}}}]},
         "comment": comment}
    if requester:
        t["requester"] = requester
    return {"ticket": t}


def check_rules(s, env, pairs):
    """Read-only. SecureTrack rule search per old IP (endpoint not yet confirmed at PG&E).
    A 0 can still miss an IP that only sits inside a subnet/range object - review before
    relying on ONLY_WITH_RULES."""
    url = f"https://{HOSTS[env]}/securetrack/api/rule_search"
    cache_file = OUTPUT_DIR / f"rule_check_cache_{env}.json"   # resume: saved after every IP
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    done = sum(1 for p in pairs if isinstance(cache.get(p["old_ip"]), dict))
    print(f"  {done} IPs already counted (cache), {len(pairs) - done} to check")
    errors_in_row = 0
    for p in pairs:
        if isinstance(cache.get(p["old_ip"]), dict):
            p.update(cache[p["old_ip"]])
            continue
        if errors_in_row >= 5:
            p["rule_count"], p["rule_devices"] = "not checked", "stopped after 5 errors in a row"
            continue
        try:
            r = s.get(url, params={"search_text": p["old_ip"]}, timeout=120)
            if r.status_code in (401, 403):   # stop: retrying would only risk locking the account
                sys.exit(f"rule check: HTTP {r.status_code} from SecureTrack as this user - "
                         "account has no SecureTrack REST access here. Nothing else was tried.")
            r.raise_for_status()
            devs = as_list((r.json().get("device_list") or {}).get("device"))
            p["rule_count"] = sum(int(d.get("rule_count") or 0) for d in devs)
            p["rule_devices"] = sum(1 for d in devs if int(d.get("rule_count") or 0) > 0)
            cache[p["old_ip"]] = {"rule_count": p["rule_count"], "rule_devices": p["rule_devices"]}
            cache_file.write_text(json.dumps(cache, indent=1))
            errors_in_row = 0
        except Exception as e:  # noqa: BLE001 - record and keep going, read-only
            p["rule_count"], p["rule_devices"] = "error", str(e)[:120]
            errors_in_row += 1
        print(f"  {p['old_ip']:<16} rules={p['rule_count']}")
        if errors_in_row == 5:
            print("  5 errors in a row - Tufin looks down. Stopping; rerun later to resume.")
    have = [p for p in pairs if isinstance(p.get("rule_count"), int)]
    print(f"Counted {len(have)}/{len(pairs)}: {sum(1 for p in have if p['rule_count'] > 0)} "
          f"with rules, {sum(1 for p in have if p['rule_count'] == 0)} with none")


def probe(s, env, ticket_id):
    base = sc_base(env)
    if ticket_id:
        r = s.get(f"{base}/tickets/{ticket_id}", timeout=60)
        print(r.status_code)
        r.raise_for_status()
        t = r.json().get("ticket", {})
        OUTPUT_DIR.mkdir(exist_ok=True)
        out = OUTPUT_DIR / f"sample_clone_ticket_{ticket_id}.json"
        out.write_text(json.dumps(r.json(), indent=2))
        print(f"workflow: {t.get('workflow', {}).get('name')}  status: {t.get('status')}")
        for st in as_list(t.get("steps", {}).get("step")):
            print(f"step: {st.get('name')}")
            for task in as_list(st.get("tasks", {}).get("task")):
                for f in as_list(task.get("fields", {}).get("field")):
                    print(f"   {f.get('@xsi.type'):<32} {f.get('name')}")
        print(f"full JSON -> {out}  (production data if prod - keep it in the team)")
        return
    r = s.get(f"{base}/workflows", params={"name": WORKFLOW_NAME}, timeout=60)
    print(r.status_code)
    r.raise_for_status()
    d = r.json()      # this workflow type comes back as {"clone_server_policy_workflow": {...}}
    wf = next((v for k, v in d.items() if k.endswith("workflow")), d)
    print(f"active: {wf.get('is_active')}  {wf.get('invalidity_reason') or ''}")
    print(f"workflow id: {wf.get('id')}  name: {wf.get('name')}")
    for st in as_list((wf.get("steps") or {}).get("step")):
        print(f"step: {st.get('name')}")
        for f in as_list((st.get("fields") or {}).get("field")):
            print(f"   {f.get('@xsi.type', f.get('type')):<32} {f.get('name')}")
    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "workflow_definition.json").write_text(json.dumps(r.json(), indent=2))


def load_state(env):
    f = OUTPUT_DIR / f"f5_clone_state_{env}.json"
    return f, (json.loads(f.read_text()) if f.exists() else {})


def status(s, env):
    f, state = load_state(env)
    if not state:
        sys.exit(f"no tickets in {f}")
    rows = []
    for old, v in state.items():
        r = s.get(f"{sc_base(env)}/tickets/{v['ticket_id']}", timeout=60)
        t = r.json().get("ticket", {}) if r.ok else {}
        v["status"] = t.get("status", f"HTTP {r.status_code}")
        v["current_step"] = (t.get("current_step") or {}).get("name", "")
        rows.append({"old_ip": old, **v})
        print(f"  {v['ticket_id']:>8}  {old:<16} -> {v['new_ip']:<16} {v['status']:<12} {v['current_step']}")
    f.write_text(json.dumps(state, indent=2))
    write_csv(OUTPUT_DIR / f"f5_clone_status_{env}_{datetime.now():%Y%m%d_%H%M}.csv", rows)


def write_csv(path, rows):
    if not rows:
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(f"-> {path}")


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", choices=HOSTS, required=True)
    ap.add_argument("--input", nargs="*", default=[])
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--ticket", help="with --probe: dump this existing ticket")
    ap.add_argument("--check-rules", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--only-with-rules", action="store_true",
                    help="run the rule check (cached) and ticket only old IPs found in rules")
    ap.add_argument("--live", action="store_true", help="actually create tickets")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    OUTPUT_DIR.mkdir(exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M}"

    if a.probe or a.status:
        s, _ = session(a.env)
        return probe(s, a.env, a.ticket) if a.probe else status(s, a.env)

    if not a.input:
        sys.exit("--input <mapping .xlsx/.csv> required")
    missing = [n for n, v in (("PROJECT_NAME", PROJECT_NAME), ("CRQ_NUMBER", CRQ_NUMBER),
                              ("CHARGE_CODE", CHARGE_CODE)) if not v.strip()]
    if a.live and missing:
        sys.exit(f"Fill in {', '.join(missing)} at the top of the script before a --live run.")

    # Phase 0
    rows = read_pairs(a.input)
    pairs, problems = validate(rows)
    print(f"Phase 0: {len(rows)} rows, {len(pairs)} valid pairs, {len(problems)} problems")
    write_csv(OUTPUT_DIR / f"phase0_problems_{stamp}.csv", problems)
    for p in problems[:20]:
        print(f"  row {p['row']}: {p['old_ip']} -> {p['new_ip']}: {p['problem']}")

    state_file, state = load_state(a.env)
    todo = [p for p in pairs if p["old_ip"] not in state]
    print(f"{len(pairs) - len(todo)} already ticketed (state file), {len(todo)} to go")

    only_with_rules = ONLY_WITH_RULES or a.only_with_rules
    if only_with_rules:
        a.check_rules = True          # counts come from the cache when already checked
    need_session = a.check_rules or a.live
    s, user = session(a.env) if need_session else (None, None)

    if a.check_rules:
        print("Rule check (read-only):")
        check_rules(s, a.env, todo)
        write_csv(OUTPUT_DIR / f"rule_check_{a.env}_{stamp}.csv", todo)
        if not a.live and not only_with_rules:
            return
    if only_with_rules:
        unknown = [p for p in todo if not isinstance(p.get("rule_count"), int)]
        zero = [p for p in todo if p.get("rule_count") == 0]
        todo = [p for p in todo if isinstance(p.get("rule_count"), int) and p["rule_count"] > 0]
        print(f"Only with rules: {len(todo)} to ticket, {len(zero)} with no rules (skipped), "
              f"{len(unknown)} not checked/error (skipped - rerun to finish the check)")
        write_csv(OUTPUT_DIR / f"skipped_no_rules_{a.env}_{stamp}.csv", zero + unknown)
    if a.limit:
        todo = todo[:a.limit]

    requester = REQUESTER or user
    mode = "LIVE" if a.live else "DRY RUN"
    print(f"Phase 1 [{mode}] {a.env}: {len(todo)} clone tickets on '{WORKFLOW_NAME}'")
    dry_dir = OUTPUT_DIR / f"dry_run_bodies_{stamp}"
    results = []
    for i, p in enumerate(todo, 1):
        body = ticket_body(p, requester)
        if not a.live:
            dry_dir.mkdir(exist_ok=True)
            (dry_dir / f"{p['old_ip']}.json").write_text(json.dumps(body, indent=2))
            results.append({**p, "result": "dry run"})
            continue
        r = s.post(f"{sc_base(a.env)}/tickets", data=json.dumps(body), timeout=120)
        if r.status_code in (200, 201):
            tid = r.headers.get("Location", "").rstrip("/").split("/")[-1]
            state[p["old_ip"]] = {"new_ip": p["new_ip"], "ticket_id": tid,
                                  "app_id": p["app_id"], "vip_name": p["vip_name"],
                                  "created": datetime.now().isoformat(timespec="seconds")}
            state_file.write_text(json.dumps(state, indent=2))   # saved after every ticket
            results.append({**p, "result": "created", "ticket_id": tid})
            print(f"  [{i}/{len(todo)}] {p['old_ip']} -> {p['new_ip']}  ticket {tid}")
        else:
            results.append({**p, "result": f"HTTP {r.status_code}", "error": r.text[:400]})
            print(f"  [{i}/{len(todo)}] {p['old_ip']} FAILED {r.status_code}: {r.text[:300]}")
            if r.status_code in (401, 403):
                sys.exit("auth/permission failure - is this account a step-1 requester on the workflow?")
        if a.live and i < len(todo):
            print(f"      next ticket in {SLEEP_BETWEEN_POSTS:.0f}s")
            time.sleep(SLEEP_BETWEEN_POSTS)
    if not a.live:
        print(f"dry-run bodies -> {dry_dir}")
    write_csv(OUTPUT_DIR / f"phase1_{a.env}_{mode.replace(' ', '_').lower()}_{stamp}.csv", results)


if __name__ == "__main__":
    main()
