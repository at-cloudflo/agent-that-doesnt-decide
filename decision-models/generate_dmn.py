"""Generates decision-models/quotation-policy.dmn (DMN 1.3)."""
import itertools, sys
NS = "https://www.omg.org/spec/DMN/20191111/MODEL/"
ids = itertools.count(1)
def nid(p): return f"{p}_{next(ids):03d}"
def esc(s): return s.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")

INPUTS = [
 ("Customer Status","string","Authoritative CRM status: ACTIVE, CREDIT_HOLD, SUSPENDED"),
 ("Customer Tier","string","Authoritative CRM segment: PLATINUM, GOLD, SILVER, STANDARD"),
 ("Contract Status","string","Authoritative contract status: ACTIVE, EXPIRED, NONE"),
 ("Total Units","number","Total units in the registered proposal"),
 ("List Price Total","number","Sum of authoritative list prices x quantities (trusted pricing service)"),
 ("Supplier Cost Total","number","Sum of authoritative supplier costs x quantities (restricted)"),
 ("Requested Discount","number","Additional commercial discount requested by the proposal, percent"),
]
# decision: (name, typeRef, requires(list of input/decision names), hit, inputs[(label,type)], outputs[(label,type)], rules[[in..],[out..]], description)
D = [
 ("Customer Eligibility","boolean",["Customer Status"],"UNIQUE",
   [("Customer Status","string")],[("Customer Eligibility","boolean")],
   [(['"ACTIVE"'],["true"]),(['not("ACTIVE")'],["false"])],
   "Only ACTIVE customers may receive automated quotations."),
 ("Contract Eligibility","boolean",["Contract Status"],"UNIQUE",
   [("Contract Status","string")],[("Contract Eligibility","boolean")],
   [(['"ACTIVE"'],["true"]),(['not("ACTIVE")'],["false"])],
   "Contract-based pricing applies only to ACTIVE contracts."),
 ("Volume Discount","number",["Total Units"],"UNIQUE",
   [("Total Units","number")],[("Volume Discount","number")],
   [(["< 100"],["0"]),(["[100..250)"],["2"]),(["[250..500)"],["3"]),([">= 500"],["5"])],
   "Automatic volume entitlement (percent) by total units."),
 ("Customer Discount","number",["Customer Tier","Contract Eligibility"],"UNIQUE",
   [("Customer Tier","string"),("Contract Eligibility","boolean")],[("Customer Discount","number")],
   [(['"PLATINUM"',"true"],["3"]),(['"PLATINUM"',"false"],["2"]),
    (['"GOLD"',"true"],["2"]),(['"GOLD"',"false"],["1"]),
    (['"SILVER"',"-"],["1"]),(['not("PLATINUM","GOLD","SILVER")',"-"],["0"])],
   "Automatic customer-segment entitlement (percent)."),
 ("Authorized Selling Price","number",["List Price Total","Volume Discount","Customer Discount","Requested Discount"],"UNIQUE",
   [("List Price Total","number")],[("Authorized Selling Price","number")],
   [([">= 0"],["decimal(List Price Total * (1 - (Volume Discount + Customer Discount) / 100) * (1 - Requested Discount / 100), 2)"]),
    (["< 0"],["0"])],
   "List total less automatic entitlements, less the requested commercial discount."),
 ("Profit Margin","number",["Authorized Selling Price","Supplier Cost Total"],"UNIQUE",
   [("Authorized Selling Price","number")],[("Profit Margin","number")],
   [(["> 0"],["decimal((Authorized Selling Price - Supplier Cost Total) / Authorized Selling Price * 100, 4)"]),
    (["<= 0"],["-100"])],
   "Gross margin percent on the authorized selling price. Never supplied by the agent."),
 ("Authorization Outcome","string",["Customer Eligibility","Requested Discount","Profit Margin"],"UNIQUE",
   [("Customer Eligibility","boolean"),("Requested Discount","number"),("Profit Margin","number")],
   [("Authorization Outcome","string")],
   [(["false","-","-"],['"CUSTOMER_NOT_ELIGIBLE"']),
    (["true","< 0, > 30","-"],['"INVALID_DISCOUNT_REQUEST"']),
    (["true","[0..30]","< 10"],['"MINIMUM_MARGIN_NOT_MET"']),
    (["true","[0..30]","[10..20]"],['"MARGIN_REQUIRES_FINANCE_REVIEW"']),
    (["true","[0..10]","> 20"],['"WITHIN_AUTO_APPROVAL_POLICY"']),
    (["true","(10..20]","> 20"],['"DISCOUNT_REQUIRES_MANAGER"']),
    (["true","(20..30]","> 20"],['"DISCOUNT_REQUIRES_DIRECTOR"'])],
   "Illustrative fictional policy: margin x requested-discount authorization matrix. Emits an internal reason code."),
 ("Quotation Authorization","string",["Authorization Outcome"],"UNIQUE",
   [("Authorization Outcome","string")],[("Quotation Authorization","string")],
   [(['"WITHIN_AUTO_APPROVAL_POLICY"'],['"APPROVED"']),
    (['"MARGIN_REQUIRES_FINANCE_REVIEW","DISCOUNT_REQUIRES_MANAGER","DISCOUNT_REQUIRES_DIRECTOR"'],['"PENDING_APPROVAL"']),
    (['"CUSTOMER_NOT_ELIGIBLE","INVALID_DISCOUNT_REQUEST","MINIMUM_MARGIN_NOT_MET"'],['"REJECTED"'])],
   "Quotation status derived from the authorization outcome."),
 ("Required Approval Level","string",["Authorization Outcome"],"UNIQUE",
   [("Authorization Outcome","string")],[("Required Approval Level","string")],
   [(['"WITHIN_AUTO_APPROVAL_POLICY"'],['"NONE"']),
    (['"MARGIN_REQUIRES_FINANCE_REVIEW"'],['"FINANCE"']),
    (['"DISCOUNT_REQUIRES_MANAGER"'],['"MANAGER"']),
    (['"DISCOUNT_REQUIRES_DIRECTOR"'],['"DIRECTOR"']),
    (['"CUSTOMER_NOT_ELIGIBLE","INVALID_DISCOUNT_REQUEST","MINIMUM_MARGIN_NOT_MET"'],['"NOT_APPLICABLE"'])],
   "Human approval authority required before finalization."),
]
inp_id = {}
out = [f'<?xml version="1.0" encoding="UTF-8"?>',
 f'<!-- NexaSupply quotation policy. Fictional, synthetic, illustrative only. Not an industry standard. -->',
 f'<definitions xmlns="{NS}" xmlns:feel="https://www.omg.org/spec/DMN/20191111/FEEL/" '
 f'id="nexasupply_quotation_policy" name="NexaSupply Quotation Policy" namespace="https://example.org/nexasupply/dmn/quotation-policy" '
 f'expressionLanguage="https://www.omg.org/spec/DMN/20191111/FEEL/">',
 '  <description>Model version 1.2.0. Evaluates authoritative facts retrieved inside the trusted boundary.</description>']
for name,t,desc in INPUTS:
    i = nid("input"); inp_id[name]=i
    out.append(f'  <inputData id="{i}" name="{name}"><description>{esc(desc)}</description><variable id="{nid("var")}" name="{name}" typeRef="{t}"/></inputData>')
dec_id = {}
for (name,t,req,hit,ins,outs,rules,desc) in D:
    did = nid("decision"); dec_id[name]=did
    out.append(f'  <decision id="{did}" name="{name}">')
    out.append(f'    <description>{esc(desc)}</description>')
    out.append(f'    <variable id="{nid("var")}" name="{name}" typeRef="{t}"/>')
    for r in req:
        if r in inp_id: out.append(f'    <informationRequirement id="{nid("ir")}"><requiredInput href="#{inp_id[r]}"/></informationRequirement>')
        else: out.append(f'    <informationRequirement id="{nid("ir")}"><requiredDecision href="#{dec_id[r]}"/></informationRequirement>')
    out.append(f'    <decisionTable id="{nid("dt")}" hitPolicy="{hit}" outputLabel="{name}">')
    for lab,tt in ins:
        out.append(f'      <input id="{nid("in")}" label="{lab}"><inputExpression id="{nid("ie")}" typeRef="{tt}"><text>{lab}</text></inputExpression></input>')
    for lab,tt in outs:
        out.append(f'      <output id="{nid("out")}" label="{lab}" name="{lab}" typeRef="{tt}"/>')
    for ri,(ie,oe) in enumerate(rules):
        out.append(f'      <rule id="{nid("rule")}">' + "".join(f'<inputEntry id="{nid("ie")}"><text>{esc(x)}</text></inputEntry>' for x in ie)
                   + "".join(f'<outputEntry id="{nid("oe")}"><text>{esc(x)}</text></outputEntry>' for x in oe) + '</rule>')
    out.append('    </decisionTable>')
    out.append('  </decision>')
out.append('</definitions>')
open(sys.argv[1],'w').write("\n".join(out)+"\n")
