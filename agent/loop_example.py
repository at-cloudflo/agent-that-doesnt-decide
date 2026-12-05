"""Simplified agent loop, as printed in the article.

It stops at the first proposal the policy accepts. Ranking by the business objective is the
optimize_candidates tool's job. `propose` stands in for the model: given the context and the
feedback so far it returns (items, discount) to try next, or None to stop.
Tested in tests/integration/test_loop_example.py.
"""
def work_case(tools, case_token, propose, max_rounds=6):
    ctx = tools["get_case_context"](case_token)        # sanitized: no identity, no costs
    if ctx["clarifications_needed"] or ctx["conflicts"]:
        return tools["escalate_to_human"](case_token, "Information missing")

    feedback, parent = [], None
    for _ in range(max_rounds):
        idea = propose(ctx, tools, feedback)           # the model explores; tools fetch options
        if idea is None:
            break
        items, discount = idea                         # products, quantities, discount asked
        proposal = tools["create_candidate_proposal"](
            case_token, items, discount, parent_proposal_token=parent)
        verdict = tools["evaluate_proposal"](proposal["proposal_token"])
        if "error" in verdict:                         # evaluation budget or probing limit
            break
        if verdict["status"] in ("APPROVED", "APPROVAL_REQUIRED"):
            # The agent asks. Execution re-verifies and decides whether to issue.
            return tools["request_proposal_finalization"](proposal["proposal_token"])
        feedback.append(verdict["reason_codes"])       # a coarse code, no numbers behind it
        parent = proposal["proposal_token"]

    return tools["escalate_to_human"](case_token, "No permitted proposal found")
