# NPS Recertification Automation – Team Demo Playbook

Dec 9, 2026 · @HARDIK

## Overview

Over the last six months, the annual firewall rule recertification went from a manual SharePoint process to a set of Python scripts that run against Tufin. The manual process failed internal audit (the HRV finding). The scripts now cover the whole loop: tag each rule with its App ID, notify owners, track their decisions in SecureChange tickets, escalate owners who don't answer, hand the non-responders to MEA for account disable, and report status to Power BI.

**Scale:** about 59,000 Palo Alto rules in Tufin across GDN, ODN and UDN. About 37,000 now carry an App ID tag.

**How the demo runs:** six live sections, in the order a rule moves through the campaign. Every demo script is a dry run or a test run. Emails come only to me, nothing is written to Tufin, SecureChange or MEA, and outputs go to a separate demo folder.

**Not covered today:** the F5 VIP clone, the rule-detail lookup (app\_rule\_details), the Infoblox export, the ServiceNow change integration and the job watchdog.

## Before the demo

Set up the morning of the demo; the two long pulls need about 20 minutes each.

- [ ] Copy the `Demo` folder into `NPS-Automation\`, next to `Notify`, `RecertProcessor`, `Escalation` and `HRVExport`.
- [ ] In the PowerShell window you'll demo from, set the Tufin login so nothing prompts on screen: `$env:SECURETRACK_USER="ticketAPI"` and `$env:SECURETRACK_PASSWORD` (from PAPM). Never type the password while sharing your screen.
- [ ] Run `py demo_2_tag_app_ids.py --full` and `py demo_7_hrv_export.py --full` ahead of time. Keep both output workbooks open to show.
- [ ] Run `py demo_5_escalation.py Notice` once and check the email arrives in your inbox.
- [ ] Open the live `HRV_Owner_Recert_Status.xlsx` in the HRV Power BI folder as a backup for section 7.
- [ ] Close any email you don't want on screen; the demo emails all land in your inbox with **\[DEMO\]** in the subject.

**What the demo guard does** (`demo_common.py`, loaded by every demo script):

- **Mail:** every email is sent only to h2pr@pge.com. The console prints who it would have gone to.
- **Network:** read-only. Logins and Tufin queries are allowed. Any write is blocked and printed: Tufin description updates, SecureChange tickets, MuleSoft/MEA calls and Teams cards.
- **Files:** outputs go to `Demo\demo_output\<section>\`. The real ticket ledger, escalation state, HRV Power BI folder and notification log are never written.
- **Scripts:** the demo uses your real scripts unchanged. It only overrides their settings for the run.

## Run order

About 30 minutes. Run every command from the `Demo` folder.

| # | Section | Demo command | Real script(s) | Time |
| --- | --- | --- | --- | --- |
| 1 | The problem | none | none | 2 min |
| 2 | Tag App IDs | `py demo_2_tag_app_ids.py` | tag\_app\_ids.py | 4 min |
| 3 | Notify owners | `py demo_3_notify_owners.py` | notify\_rule\_owners.py | 4 min |
| 4 | Recert tickets | `py demo_4_recert_tickets.py` | reconcile\_tickets.py, sc\_recert\_submit.py | 5 min |
| 5 | Escalation | `py demo_5_escalation.py all` | escalation\_notify\_demo.py | 6 min |
| 6 | Account disable | `py demo_6_mea.py` | mea\_token\_test.py, mea\_disable.py | 4 min |
| 7 | Reporting | `py demo_7_hrv_export.py` | hrv\_owner\_export.py | 3 min |
| 8 | What's next | none | none | 3 min |

## Section by section

### 1. The problem (talk only)

- Every Palo Alto rule must be recertified by its owner each year; about 59,000 rules.
- The old process was SharePoint lists and manual emails. Internal audit failed it (the HRV finding).
- Owner roles (IT SME, Backup, IT Lead, Client Owner, IT Director and others) live in AMPS, not in Tufin. Connecting rules to owners was the first problem to solve.

**Say:** "Six months ago this was spreadsheets and manual chasing. Each step I'll show replaces one of those manual steps."

### 2. Tag App IDs into Tufin

**What it does:** reads the owner lists and the Rule ID mapping, finds each rule in Tufin, and writes `app_id: APP-xxxx` into the rule description. That one tag links every rule to its owners. Rules other teams already tag (`##RLM##`) are skipped on purpose.

**Run:** `py demo_2_tag_app_ids.py` (quick, first 2,000 rules). Show the `--full` output you ran beforehand.

**Show:** `tag_plan.xlsx`: each rule, its App ID, and write or skip with the reason.

**Say:** "This tagged about 37,000 rules in production. Today it's a dry run, so it only shows the plan."

### 3. Notify rule owners

**What it does:** groups rules by owner and sends each owner one email with their rules attached. The attachment has a Decision dropdown: Recertify, Clean up / Remove, or Review with the team. Live in production since the summer.

**Run:** `py demo_3_notify_owners.py` (one sample owner), or `py demo_3_notify_owners.py <CorpID>` for a specific owner.

**Show:** the email in your inbox and its Excel attachment.

**Say:** "One email per owner, all their rules in one sheet, one standard way to answer."

### 4. Recertification tickets in SecureChange

**What it does:** turns owner decisions into real RLM recertification tickets through the SecureChange API, up to 300 rules each. The reconcile report then shows which ticket each rule is in, or why it isn't in one.

**Run:** `py demo_4_recert_tickets.py` (or `--offline` to skip the Tufin login).

**Show:**

1. `ticket_reconciliation.xlsx`: Summary tab, then the Not ticketed tab.
2. `sc_preview_batch1.json`: the exact ticket the script would create for five rules.

**Say:** "212 tickets covering 99.96% of the rules. Swapnil's team works them in SecureChange like any other ticket."

### 5. Escalation ladder

**What it does:** each day it finds rules still not recertified and emails the owners at the stage that's due. Each stage widens the CC list:

| Stage | To | CC |
| --- | --- | --- |
| Notice | IT SME + Backup | Swapnil, Nitin |
| Reminder | IT SME + Backup | Swapnil, Nitin |
| Escalation | IT SME + Backup | + IT Lead |
| Final | IT SME + Backup | + Client Owner, IT Director; disable warning |
| Disable | Swapnil, Nitin, Megan, app leadership | the owners; account handed to MEA |

**Run:** `py demo_5_escalation.py all`, or one stage at a time: `py demo_5_escalation.py Escalation`.

**Show:** the five emails. The orange banner in each lists the real To and CC it would have used. Open one attachment: source, destination, ports, and the Recertify? and Recertification Date columns.

**Say:** "Owners who answer drop out automatically. Only the primary IT SME can ever be disabled, never leaders."

### 6. Account disable through MEA

**What it does:** at the deadline, the disable list goes to MEA (SailPoint) through the MuleSoft API. The login uses a certificate in Entra ID, with no password stored. Five accounts or fewer are disabled automatically; more than five create approval items for Swapnil, Nitin, Megan and Rey.

**Run:** `py demo_6_mea.py` (or `--dry-only` if the certificate isn't on this machine).

**Show:**

1. The token test: audience and issuer match what MuleSoft checks. The token itself is never shown.
2. The dry run: the exact request for the QA test accounts KXYB and DUL8.

**Say:** "This disabled the two QA test accounts end to end in non-prod on 11/10. Prod is waiting on the MuleSoft prod URL."

### 7. Reporting (HRV Power BI feed)

**What it does:** pulls every Palo Alto rule from Tufin weekly and writes owner status per App ID for Dave's Power BI report and Nitin's Watch Tower page. It also keeps a trend history.

**Run:** `py demo_7_hrv_export.py` (quick, 2,000 rules). Show the `--full` output, or the live file in the HRV Power BI folder.

**Show:** the Owner Status and Rules tabs, and the RAG column: Green if certified within 9 months, Amber 9 to 12 months, Red if older or never.

**Say:** "Leadership sees status by owner without anyone building a report by hand."

### 8. What's next (talk only)

- MEA in production: MuleSoft prod URL and policy.
- Move the scripts from my laptop to a server with a service account, with credentials from Safeguard.
- Read owner decisions straight from Tufin instead of re-exported sheets.
- App IDs for the roughly 21,500 rules that still have none.
- The next campaign with the production ladder and dates.

## If something breaks

Don't debug live: switch to the output you prepared and keep going.

| Problem | What to do |
| --- | --- |
| Tufin login fails or is slow | Show the `--full` outputs from the morning run. Sections 2, 4 and 7 need Tufin; `py demo_4_recert_tickets.py --offline` still works |
| No email arrives | Check the console's `MAIL` line. Open the `.eml` copy in `demo_output\5_escalation\evidence` |
| Token test fails | Run `py demo_6_mea.py --dry-only`; the dry-run request is the important part |
| "Can't find ...\\xxx.py" | The `Demo` folder isn't next to the script folders; move it into `NPS-Automation\` |
| A line says `BLOCKED (demo is read-only)` | Expected: the guard stopped a write. Point it out as a safety feature |
