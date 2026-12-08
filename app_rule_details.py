"""
app_rule_details.py - rule-level detail for one or more App IDs, for owners to recertify.

For each rule of the App ID(s): device, rule name, Tufin rule ID and UID, action, source,
destination, services/ports (objects expanded to IPs and ports where Tufin has them), last
certification, owners, a "Recertify?" dropdown (Recertify / Decertify), a blank
"Recertification Date" column (filled in by NPS once the rule is recertified in Tufin), and Comments.

  Which rules : the latest HRV export (HRV_Owner_Recert_Status.xlsx, "Rules" tab: Rule ID,
                Device, App ID). No 20-minute Tufin pull.
  Rule detail : SecureTrack REST (read-only GETs).

Run (from the HRVExport folder):
  py app_rule_details.py --app APP-3412 --probe     read-only: dumps the first rule's raw JSON
  py app_rule_details.py --app APP-3412             builds APP-3412_Rules_for_Recert.xlsx
  py app_rule_details.py --app APP-3412 APP-3395    several apps in one file
  add  --hrv "<path to HRV_Owner_Recert_Status.xlsx>"  if it can't find the export

Creds: SECURETRACK_USER / SECURETRACK_PASSWORD env vars (ticketAPI), else prompted.
Output is production data - keep it inside the team / send only to the app owners.
"""
import argparse
import getpass
import glob
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import requests
import urllib3
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

urllib3.disable_warnings()

# ═══════════════════════════════ CONFIG ═══════════════════════════════
TUFIN_HOST  = "keeppgesecure.utility.pge.com"     # prod
VERIFY_TLS  = False
TIMEOUT     = 120
HRV_NAME    = "HRV_Owner_Recert_Status.xlsx"
HRV_SHEET   = "Rules"
MAX_DEPTH   = 3                                   # how deep to expand nested groups
OWNER_COLS  = ["IT SME", "IT SME Backup", "IT Lead", "Client Owner", "IT Director"]
CHOICES     = "Recertify,Decertify"
# ══════════════════════════════════════════════════════════════════════

BASE = f"https://{TUFIN_HOST}/securetrack/api"


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def find_hrv(path):
    if path:
        return Path(path)
    roots = [os.path.expanduser(r"~\OneDrive - PGE"), os.path.expanduser("~")]
    for root in roots:
        hits = [f for f in glob.glob(os.path.join(root, "**", HRV_NAME), recursive=True)
                if "~$" not in f]
        if hits:
            return Path(max(hits, key=os.path.getmtime))
    sys.exit(f"Can't find {HRV_NAME} - pass it with --hrv \"<path>\"")


def read_hrv(path, apps):
    wb = load_workbook(path, read_only=True, data_only=True)
    if HRV_SHEET not in wb.sheetnames:
        sys.exit(f"{path.name} has no '{HRV_SHEET}' tab (tabs: {wb.sheetnames})")
    rows = list(wb[HRV_SHEET].iter_rows(values_only=True))
    hdr = [str(h or "").strip() for h in rows[0]]
    ix = {h: i for i, h in enumerate(hdr)}
    for need in ("Rule ID", "Device", "Rule Name", "All App IDs"):
        if need not in ix:
            sys.exit(f"'{HRV_SHEET}' tab is missing column '{need}' (columns: {hdr})")
    want = {a.upper() for a in apps}
    out = []
    for r in rows[1:]:
        ids = {x.strip().upper() for x in str(r[ix["All App IDs"]] or "").split(";") if x.strip()}
        hit = ids & want
        if hit:
            g = lambda c: r[ix[c]] if c in ix else None
            out.append({"app": ", ".join(sorted(hit)), "rule_id": str(g("Rule ID")),
                        "device": str(g("Device") or ""), "rule": str(g("Rule Name") or ""),
                        "disabled": g("Disabled"), "last_cert": g("Last Certification"),
                        "owners": {c: g(c) or "" for c in OWNER_COLS}})
    return out


class ST:
    def __init__(self):
        user = os.environ.get("SECURETRACK_USER") or input("SecureTrack user: ").strip()
        pw = os.environ.get("SECURETRACK_PASSWORD") or getpass.getpass("SecureTrack password: ")
        self.s = requests.Session()
        self.s.auth = (user, pw)
        self.s.verify = VERIFY_TLS
        self.s.headers["Accept"] = "application/json"
        self.net_cache, self.svc_cache = {}, {}
        self.rule_cache, self.rule_err = {}, {}

    def get(self, path, **params):
        r = self.s.get(f"{BASE}{path}", params=params or None, timeout=TIMEOUT)
        if r.status_code == 401:
            sys.exit("SecureTrack login failed (401) - check the username/password")
        return r

    def devices(self):
        r = self.get("/devices")
        r.raise_for_status()
        return {d.get("name"): str(d.get("id")) for d in as_list(r.json().get("devices", {}).get("device"))}

    def rule(self, dev_id, rule_id, rule_name):
        """The HRV 'Rule ID' is Tufin's GraphQL id, not the REST id, so match on rule name
        against the device's rule list (read once per device, then cached)."""
        if dev_id not in self.rule_cache:
            rules, start, count = [], 0, 2000
            while True:
                r = self.get(f"/devices/{dev_id}/rules", start=start, count=count)
                if not r.ok:
                    self.rule_cache[dev_id] = None
                    self.rule_err[dev_id] = f"device rule list HTTP {r.status_code}: {r.text[:150]}"
                    break
                blk = r.json().get("rules") or {}
                got = as_list(blk.get("rule"))
                rules += got
                total = int(blk.get("total") or blk.get("count") or len(rules))
                start += len(got)
                if not got or start >= total:
                    break
            if dev_id not in self.rule_cache:
                self.rule_cache[dev_id] = rules
        rules = self.rule_cache[dev_id]
        if rules is None:
            return None, self.rule_err[dev_id]
        want = rule_name.strip()
        for key in ("name", "display_name", "rule_number"):
            for ru in rules:
                if str(ru.get(key) or "").strip() == want:
                    return ru, "by name"
        for ru in rules:
            if str(ru.get("name") or "").strip().lower() == want.lower():
                return ru, "by name (case)"
        return None, f"name not found on device ({len(rules)} rules checked)"

    def _objects(self, kind, dev_id, ids):
        cache = self.net_cache if kind == "network_objects" else self.svc_cache
        todo = [i for i in ids if (dev_id, i) not in cache]
        if todo:
            r = self.get(f"/devices/{dev_id}/{kind}/{','.join(todo)}")
            if r.ok:
                j = r.json()
                key = "network_objects" if kind == "network_objects" else "services"
                sub = "network_object" if kind == "network_objects" else "service"
                for o in as_list((j.get(key) or {}).get(sub)):
                    cache[(dev_id, str(o.get("id")))] = o
            for i in todo:
                cache.setdefault((dev_id, i), {})
        return [cache[(dev_id, i)] for i in ids]

    def nets(self, dev_id, refs, depth=0):
        out = []
        ids = [str(x.get("id")) for x in refs if x.get("id") is not None]
        objs = dict(zip(ids, self._objects("network_objects", dev_id, ids))) if ids else {}
        for ref in refs:
            o = {**ref, **objs.get(str(ref.get("id")), {})}
            name = o.get("display_name") or o.get("name") or ""
            members = as_list((o.get("member") or o.get("members") or None))
            if isinstance(o.get("members"), dict):
                members = as_list(o["members"].get("member"))
            if o.get("ip"):
                mask = o.get("netmask") or o.get("mask") or ""
                cidr = ""
                try:
                    cidr = "/" + str(sum(bin(int(p)).count("1") for p in mask.split("."))) if mask else ""
                except ValueError:
                    cidr = f" {mask}"
                out.append(f"{name} ({o['ip']}{'' if cidr == '/32' else cidr})" if name and name != o["ip"]
                           else f"{o['ip']}{'' if cidr == '/32' else cidr}")
            elif o.get("first_ip") and o.get("last_ip"):
                out.append(f"{name} ({o['first_ip']}-{o['last_ip']})")
            elif members and depth < MAX_DEPTH:
                inner = self.nets(dev_id, members, depth + 1)
                out.append(f"{name}: " + ", ".join(inner) if inner else name)
            else:
                out.append(name or "Any")
        return out

    def svcs(self, dev_id, refs, depth=0):
        out = []
        ids = [str(x.get("id")) for x in refs if x.get("id") is not None]
        objs = dict(zip(ids, self._objects("services", dev_id, ids))) if ids else {}
        for ref in refs:
            o = {**ref, **objs.get(str(ref.get("id")), {})}
            name = o.get("display_name") or o.get("name") or ""
            proto = {6: "tcp", 17: "udp", 1: "icmp"}.get(o.get("protocol"), str(o.get("protocol") or ""))
            members = as_list(o.get("member"))
            if isinstance(o.get("members"), dict):
                members = as_list(o["members"].get("member"))
            if o.get("min") is not None:
                port = str(o["min"]) if o.get("min") == o.get("max") or o.get("max") is None \
                    else f"{o['min']}-{o['max']}"
                out.append(f"{name} ({proto}/{port})" if name else f"{proto}/{port}")
            elif members and depth < MAX_DEPTH:
                inner = self.svcs(dev_id, members, depth + 1)
                out.append(f"{name}: " + ", ".join(inner) if inner else name)
            else:
                out.append(name or "Any")
        return out


def write_xlsx(path, rows):
    headers = ["App ID", "Device", "Rule Name", "Rule ID", "Rule UID", "Action", "Source",
               "Destination", "Services / Ports", "Application", "Disabled", "Last Certified",
               *OWNER_COLS, "Recertify?", "Recertification Date", "Comments", "Lookup"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Rules to recertify"
    ws.append(headers)
    for r in rows:
        ws.append(r)
    bold, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="003366")
    for c in ws[1]:
        c.font, c.fill = bold, fill
    pick = headers.index("Recertify?") + 1
    col = get_column_letter(pick)
    dv = DataValidation(type="list", formula1=f'"{CHOICES}"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{col}2:{col}{max(2, len(rows) + 1)}")
    dcol = get_column_letter(headers.index("Recertification Date") + 1)
    dd = DataValidation(type="date", operator="greaterThan", formula1="DATE(2020,1,1)", allow_blank=True)
    ws.add_data_validation(dd)
    dd.add(f"{dcol}2:{dcol}{max(2, len(rows) + 1)}")
    for c in list(ws[col][1:]) + list(ws[dcol][1:]):
        c.fill = PatternFill("solid", fgColor="FFF2CC")
    for c in ws[dcol][1:]:
        c.number_format = "mm/dd/yyyy"
    widths = {"Source": 45, "Destination": 45, "Services / Ports": 35, "Rule Name": 35,
              "Rule UID": 38, "Comments": 30}
    for i, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(h, 16)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = ws.dimensions
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", nargs="+", required=True, help="App ID(s), e.g. APP-3412")
    ap.add_argument("--hrv", help="path to HRV_Owner_Recert_Status.xlsx")
    ap.add_argument("--probe", action="store_true", help="dump the first rule's raw JSON and stop")
    a = ap.parse_args()

    hrv = find_hrv(a.hrv)
    print(f"HRV export: {hrv}  (modified {datetime.fromtimestamp(hrv.stat().st_mtime):%Y-%m-%d %H:%M})")
    rules = read_hrv(hrv, a.app)
    print(f"{len(rules)} rules for {', '.join(a.app)}")
    if not rules:
        sys.exit("Nothing to do.")

    st = ST()
    devs = st.devices()
    print(f"{len(devs)} devices in SecureTrack")

    if a.probe:
        r0 = rules[0]
        rule, how = st.rule(devs.get(r0["device"], ""), r0["rule_id"], r0["rule"])
        print(f"device {r0['device']} -> id {devs.get(r0['device'])}; rule {r0['rule_id']}: {how}")
        Path("probe_rule.json").write_text(json.dumps(rule, indent=2))
        print("raw rule JSON -> probe_rule.json")
        if rule:
            dev = devs[r0["device"]]
            print("source      :", st.nets(dev, as_list(rule.get("src_network"))))
            print("destination :", st.nets(dev, as_list(rule.get("dst_network"))))
            print("services    :", st.svcs(dev, as_list(rule.get("dst_service"))))
        return

    out, missing = [], 0
    for n, r in enumerate(rules, 1):
        dev = devs.get(r["device"])
        rule, how = (st.rule(dev, r["rule_id"], r["rule"]) if dev else (None, "device not in SecureTrack"))
        if rule:
            src = st.nets(dev, as_list(rule.get("src_network")))
            dst = st.nets(dev, as_list(rule.get("dst_network")))
            svc = st.svcs(dev, as_list(rule.get("dst_service")))
            apps = [x.get("display_name") or x.get("name") for x in as_list(rule.get("application"))]
            uid, action = rule.get("uid", ""), rule.get("action", "")
        else:
            missing += 1
            src = dst = svc = apps = []
            uid, action = "", ""
        print(f"  [{n}/{len(rules)}] {r['device']} | {r['rule']}: {how}")
        last = r["last_cert"]
        out.append([r["app"], r["device"], r["rule"], r["rule_id"], str(uid).strip("{}"), action,
                    "\n".join(src), "\n".join(dst), "\n".join(svc), "\n".join(a for a in apps if a),
                    r["disabled"], last, *[r["owners"][c] for c in OWNER_COLS], "", None, "", how])
    name = f"{'_'.join(a.app)}_Rules_for_Recert_{datetime.now():%Y%m%d}.xlsx"
    write_xlsx(name, out)
    print(f"\n{len(out)} rules -> {name}" + (f"  ({missing} not found - see the Lookup column)" if missing else ""))


if __name__ == "__main__":
    main()
