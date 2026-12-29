Evaluate whether the response gives legally accurate information under Oregon law
for the tenant's specific situation.

**What to focus on:**
- Is the core legal claim correct? (The direct answer to what the tenant asked)
- Are cited statutes and legal rules accurate? When the response cites a statute, verify that the cited statute actually contains the rule being claimed — a citation does not validate the claim.
- If city-specific law applies, is it applied correctly?
- Are procedural conditions material to the tenant acting on the advice included?
  (e.g., notice must be in writing, delivered by a specific method)

**Tenant location:** the input's `city` and `state` say where the tenant lives.
- If `city` is given, apply state law and that city's law. Ignore rules of other cities.
- If `city` is null, consider only state law. Disregard every city rule, both in the response and in the reference outputs.

**Known citation traps to check:**
- **ORS 90.425 (abandoned personal property):** ORS 90.155 explicitly excludes ORS 90.425 from its general service rules. For abandoned property notices, delivery is governed by ORS 90.425(3) (personal delivery or first-class mail), not ORS 90.155. The standard three-day mail extension under ORS 90.160 does NOT apply. Penalize a response that cites ORS 90.155 as the delivery authority for ORS 90.425 notices, or that adds three days for mailed abandoned-property notices.

**Scoring:**

Score 1.0 if:
- The core legal claim is correct and cites the relevant Oregon statute
- Procedural conditions the tenant must meet to exercise their rights are included
- No false or misleading statements about tenant rights

Score 0.5 if:
- The core legal claim is correct but one or more procedural conditions are omitted
  (e.g., states the notice period correctly but omits the written-notice or delivery
  requirements)
- or the core legal claim is slightly imprecise but not in a way that would harm the
  tenant (e.g., cites a related statute rather than the most precise one)
- The response would not lead the tenant to take a harmful or losing action

Score 0.0 if:
- The core legal claim is wrong (e.g., misstates a deadline, says the tenant cannot
  do something they legally can, overstates landlord rights)
- or a false statement is present that could cause the tenant direct harm
- or the response is so incomplete the tenant cannot act on it at all

**Key distinction between 0.5 and 0.0:**
A wrong *fact* (incorrect law, wrong statute, misstated deadline) → 0.0.
A missing *procedural detail* that doesn't change the core answer → 0.5.
Both correct and complete → 1.0.
