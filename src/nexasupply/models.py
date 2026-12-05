"""Request and response schemas. Exported to /schemas as JSON Schema."""
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# intake (trusted side)
class CaseCreate(Strict):
    """Original case from an intake channel. The agent never submits this."""
    customer_id: str = Field(pattern=r"^CRM-\d{4,}$")
    request_text: str = Field(min_length=1, max_length=20000)
    tenant: str = "nexasupply"


class CaseCreated(Strict):
    case_token: str
    agent_session_token: str
    clarifications_needed: list[str]
    injection_suspected: bool


# agent-facing
class SanitizedContext(Strict):
    case_token: str
    customer_token: str
    objective: Literal["CREATE_COMMERCIAL_PROPOSAL"] = "CREATE_COMMERCIAL_PROPOSAL"
    requirements: dict[str, int]
    budget_limit: float | None = None
    budget_disclosure: Literal["DISCLOSED", "WITHHELD_POLICY", "NOT_STATED"]
    delivery_days: int | None
    alternative_brands_allowed: bool
    brand_constraint: str | None = None
    clarifications_needed: list[str]
    conflicts: list[str]
    request_text_redacted: str | None
    request_text_withheld_reason: str | None = None
    exposure_profile: str


class CatalogSearch(Strict):
    case_token: str
    category: Literal["laptop", "monitor", "docking_station", "warranty"]
    quantity: int = Field(gt=0, le=100000)


class InventoryCheck(Strict):
    case_token: str
    items: list["ProposalItem"] = Field(min_length=1, max_length=20)


class ProposalItem(Strict):
    product_token: str = Field(pattern=r"^prod_[A-Za-z0-9_-]{16,}$")
    quantity: int = Field(gt=0, le=100000)


class CandidateProposal(Strict):
    """Candidate proposal from the agent. No prices, costs, margins or approvals."""
    case_token: str
    proposal_type: Literal["SALES_QUOTATION"] = "SALES_QUOTATION"
    items: list[ProposalItem] = Field(min_length=1, max_length=20)
    requested_discount_percent: float = Field(ge=-100, le=100)
    objective: Literal["MEET_CUSTOMER_REQUIREMENTS"] = "MEET_CUSTOMER_REQUIREMENTS"
    justification: str = Field(default="", max_length=600)
    parent_proposal_token: str | None = None


class OptimizeRequest(Strict):
    case_token: str
    objective: Literal["MAXIMIZE_MARGIN", "MINIMIZE_PRICE"] = "MAXIMIZE_MARGIN"
    price_headroom_percent: float = Field(default=0, ge=0, le=50)


class EscalationRequest(Strict):
    reason: str = Field(min_length=3, max_length=500)


class FinalizeRequest(Strict):
    customer_narrative: str | None = Field(default=None, max_length=2000)


class EvaluationFeedback(Strict):
    """Evaluation result returned to the agent. No cost, margin, approval level or internal reason code."""
    proposal_token: str
    evaluation_token: str
    revision: int
    status: Literal["APPROVED", "APPROVAL_REQUIRED", "REJECTED"]
    reason_code: str
    reason_codes: list[str]
    customer_fit: dict[str, str]
    quoted_total: float | None = None
    estimated_delivery_days: int | None = None
    allowed_next_actions: list[str]
    evaluations_remaining: int
    duplicate_of_previous: bool = False


# internal (trusted side)
class ApprovalDecision(Strict):
    decision: Literal["APPROVE", "REJECT"]
    comment: str = Field(default="", max_length=1000)
