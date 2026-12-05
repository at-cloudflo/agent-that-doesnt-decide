"""Runtime configuration. Defaults are for local use only; replace every secret in production."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: _env("NEXA_DB_PATH", str(ROOT / "var" / "nexasupply.db")))
    data_dir: Path = field(default_factory=lambda: Path(_env("NEXA_DATA_DIR", str(ROOT / "data"))))
    dmn_path: Path = field(default_factory=lambda: Path(_env("NEXA_DMN_PATH", str(ROOT / "decision-models" / "quotation-policy.dmn"))))
    dmn_model_version: str = field(default_factory=lambda: _env("NEXA_DMN_MODEL_VERSION", "1.2.0"))
    exposure_policy_path: Path = field(default_factory=lambda: Path(_env("NEXA_EXPOSURE_POLICY", str(ROOT / "policies" / "exposure-policy.json"))))
    exposure_profile: str = field(default_factory=lambda: _env("NEXA_EXPOSURE_PROFILE", "standard"))
    # Fernet key for the token vault. Use a KMS/HSM-managed key in production.
    vault_key: str = field(default_factory=lambda: _env("NEXA_VAULT_KEY", ""))
    # HMAC key for proposal integrity hashes and vault lookups.
    integrity_key: str = field(default_factory=lambda: _env("NEXA_INTEGRITY_KEY", "demo-integrity-key-change-me"))
    token_ttl_seconds: int = int(_env("NEXA_TOKEN_TTL_SECONDS", str(7 * 24 * 3600)))
    session_ttl_seconds: int = int(_env("NEXA_SESSION_TTL_SECONDS", str(4 * 3600)))
    decision_ttl_seconds: int = int(_env("NEXA_DECISION_TTL_SECONDS", str(24 * 3600)))
    evaluation_budget_per_case: int = int(_env("NEXA_EVAL_BUDGET", "8"))
    max_discount_probes_per_configuration: int = int(_env("NEXA_MAX_DISCOUNT_PROBES", "3"))
    rate_limit_per_minute: int = int(_env("NEXA_RATE_LIMIT_PER_MIN", "120"))
    document_dir: Path = field(default_factory=lambda: Path(_env("NEXA_DOCUMENT_DIR", str(ROOT / "var" / "documents"))))
    # Static bearer keys for demo principals. Use OIDC / workload identity in production.
    principals: dict = field(default_factory=lambda: {
        _env("NEXA_INTAKE_KEY", "intake-demo-key"): {"id": "svc:intake-portal", "type": "intake", "scopes": ["cases:create"]},
        _env("NEXA_APPROVER_FINANCE_KEY", "approver-finance-demo-key"): {"id": "user:finance-approver-01", "type": "approver", "scopes": ["approvals:decide"], "approval_levels": ["FINANCE"]},
        _env("NEXA_APPROVER_MANAGER_KEY", "approver-manager-demo-key"): {"id": "user:sales-manager-01", "type": "approver", "scopes": ["approvals:decide"], "approval_levels": ["MANAGER"]},
        _env("NEXA_APPROVER_DIRECTOR_KEY", "approver-director-demo-key"): {"id": "user:sales-director-01", "type": "approver", "scopes": ["approvals:decide"], "approval_levels": ["FINANCE", "MANAGER", "DIRECTOR"]},
        _env("NEXA_AUDITOR_KEY", "auditor-demo-key"): {"id": "user:auditor-01", "type": "auditor", "scopes": ["audit:read", "proposals:read_internal"]},
        _env("NEXA_OPS_KEY", "ops-demo-key"): {"id": "svc:order-execution", "type": "ops", "scopes": ["proposals:execute"]},
    })
    # Operator console. Off by default; auth "none" is for local use only.
    console_enabled: bool = field(default_factory=lambda: _env("NEXA_CONSOLE_ENABLED", "0") == "1")
    console_auth: str = field(default_factory=lambda: _env("NEXA_CONSOLE_AUTH", "key"))        # key | none
    console_key: str = field(default_factory=lambda: _env("NEXA_CONSOLE_KEY", ""))
    console_write: bool = field(default_factory=lambda: _env("NEXA_CONSOLE_WRITE", "0") == "1")  # model activation, demo approvals
    console_env: str = field(default_factory=lambda: _env("NEXA_CONSOLE_ENV", "local"))  # local | staging | production
    agent_runner_url: str = field(default_factory=lambda: _env("NEXA_AGENT_RUNNER_URL", ""))
    agent_runner_key: str = field(default_factory=lambda: _env("NEXA_AGENT_RUNNER_KEY", ""))
    agent_identity: str = "agent:nexasupply-quotation"
    agent_version: str = field(default_factory=lambda: _env("NEXA_AGENT_VERSION", "0.1.0"))


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings(**overrides) -> Settings:
    global _settings
    _settings = Settings(**overrides)
    return _settings
