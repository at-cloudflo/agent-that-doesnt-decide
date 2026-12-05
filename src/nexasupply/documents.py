"""Renders the commercial document on the trusted side.

Values come from systems of record and the stored evaluation. The agent never sees the document.
"""
from __future__ import annotations
import hashlib
import html
import time
from pathlib import Path
from string import Template

TEMPLATE = Template("""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Commercial Proposal $doc_id</title>
<style>body{font-family:Georgia,serif;max-width:820px;margin:40px auto;color:#1d2430}h1{font-size:22px;margin:0}
.muted{color:#5b6573;font-size:13px}table{width:100%;border-collapse:collapse;margin:18px 0}
th,td{border-bottom:1px solid #d9dde3;padding:7px 6px;text-align:left;font-size:14px}td.n,th.n{text-align:right}
.box{border:1px solid #d9dde3;padding:12px 14px;margin:14px 0}.tot td{font-weight:bold}</style></head><body>
<p class="muted">SYNTHETIC DEMONSTRATION DOCUMENT. NexaSupply is a fictional company.</p>
<h1>NexaSupply Commercial Proposal</h1>
<p class="muted">Document $doc_id &middot; Quotation $proposal_id rev. $revision &middot; Issued $issued &middot; Valid for 30 days</p>
<div class="box"><b>Prepared for</b><br>$customer_name<br>$company_name<br>$billing_address<br>$email<br>
<span class="muted">Account $customer_id &middot; Contract $contract_ref</span></div>
<table><tr><th>Item</th><th class="n">Qty</th><th class="n">Unit list price</th><th class="n">Extended</th></tr>
$rows
<tr><td colspan="3">List subtotal</td><td class="n">$list_total</td></tr>
<tr><td colspan="3">Volume entitlement ($volume_pct%) and account entitlement ($customer_pct%)</td><td class="n">&minus;$entitlement_amount</td></tr>
<tr><td colspan="3">Commercial discount ($requested_pct%)</td><td class="n">&minus;$commercial_amount</td></tr>
<tr class="tot"><td colspan="3">Total (excluding taxes, calculated at invoicing)</td><td class="n">$total</td></tr></table>
<p><b>Delivery:</b> estimated $delivery_days days from order confirmation, subject to stock at time of order.</p>
<div class="box muted">Authorization: decision $decision_id, policy model $model_version, $approval_text.<br>
Proposal integrity reference: $integrity</div>
<p class="muted">Terms per the customer's master agreement where applicable. Prices exclude taxes and freight unless stated.</p>
</body></html>
""")


def money(v: float) -> str:
    return f"${v:,.2f}"


def render_commercial_proposal(out_dir: Path, doc_id, customer, prow, content, ev, facts, approvals, contract_status):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    e = lambda v: html.escape(str(v or ""))
    o = ev["outputs"]
    rows = "\n".join(
        f"<tr><td>{e(l['name'])} ({e(l['brand'])})</td><td class='n'>{l['quantity']}</td>"
        f"<td class='n'>{money(l['unit_list_price'])}</td><td class='n'>{money(l['unit_list_price'] * l['quantity'])}</td></tr>"
        for l in facts.lines)
    list_total = facts.list_price_total
    ent_pct = float(o["Volume Discount"]) + float(o["Customer Discount"])
    after_ent = list_total * (1 - ent_pct / 100)
    total = ev["selling_price"]
    human = [a for a in approvals if not a["approver"].startswith("policy:")]
    approval_text = ("approved automatically within policy" if not human else
                     "approved by " + ", ".join(f"{a['level'].lower()} approver" for a in human))
    doc = TEMPLATE.substitute(
        doc_id=e(doc_id), proposal_id=e(prow["proposal_id"]), revision=prow["revision"],
        issued=time.strftime("%Y-%m-%d", time.gmtime()), customer_name=e(customer["customer_name"]),
        company_name=e(customer["company_name"]), billing_address=e(customer["billing_address"]), email=e(customer["email"]),
        customer_id=e(customer["customer_id"]),
        contract_ref=e(customer.get("contract_id") if contract_status == "ACTIVE" else "none active"),
        rows=rows, list_total=money(list_total), volume_pct=f"{float(o['Volume Discount']):g}",
        customer_pct=f"{float(o['Customer Discount']):g}", entitlement_amount=money(list_total - after_ent),
        requested_pct=f"{content['requested_discount_percent']:g}", commercial_amount=money(after_ent - total),
        total=money(total), delivery_days=ev["delivery_days"], decision_id=e(ev["decision_id"]),
        model_version=e(ev["model_version"]), approval_text=e(approval_text), integrity=e(prow["integrity_hash"][:16]))
    path = out_dir / f"{doc_id}.html"
    path.write_text(doc)
    return path, hashlib.sha256(doc.encode()).hexdigest()
