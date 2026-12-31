"""Decides what may run. Every agent tool call and every platform action goes through `authorize`."""
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Connector, Plan, Run
from backend.integrations.base import Tier
from backend.settings import ROOT

from . import approvals, audit

PLATFORM = "platform"


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: dict[str, Tier]
    agents: dict[str, list[str]]

    @model_validator(mode="after")
    def check(self):
        for agent, names in self.agents.items():
            for name in names:
                if name not in self.tools:
                    raise ValueError(f"policy: agent '{agent}' uses '{name}', which has no tier")
                if self.tools[name] == "T4":
                    raise ValueError(f"policy: agent '{agent}' may not have '{name}', because it changes production")
        return self

    @classmethod
    def load(cls, path: Path = ROOT / "configs" / "policy.yaml") -> "Policy":
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class Verdict(BaseModel):
    decision: Literal["allow", "needs_approval", "deny"]
    reason: str = ""
    approval_id: UUID | None = None


def authorize(db: Session, policy: Policy, run: Run, actor: str, action: str, args: dict[str, Any],
              declared_tier: Tier = "T0", connector: Connector | None = None) -> Verdict:
    """Decide, record the decision, and open an approval if one is needed.

    The caller locks `run` (see approvals.lock_run) and commits before acting on the verdict.
    """
    verdict = _decide(db, policy, run, actor, action, args, declared_tier, connector)
    audit.record(db, actor, f"policy.{verdict.decision}", action, run_id=run.id, args=args,
                 reason=verdict.reason, approval_id=verdict.approval_id)
    return verdict


def _decide(db, policy, run, actor, action, args, declared_tier, connector) -> Verdict:
    if run.status in approvals.STOPPED:
        return Verdict(decision="deny", reason=f"The run is {run.status}.")
    if action not in policy.tools:
        return Verdict(decision="deny", reason=f"'{action}' is not in the policy.")
    tier = max(policy.tools[action], declared_tier)
    if actor != PLATFORM:
        if action not in policy.agents.get(actor.removeprefix("agent:"), []):
            return Verdict(decision="deny", reason=f"{actor} may not use '{action}'.")
        if tier == "T4":
            return Verdict(decision="deny", reason="Agents cannot change production.")

    if tier == "T0":
        return Verdict(decision="allow")
    if tier == "T1":
        if connector is None:
            return Verdict(decision="deny", reason=f"'{action}' needs a connector.")
        if connector.sampling_approved:
            return Verdict(decision="allow", reason="Sampling is approved for this connector.")
        return _ask(db, run, "sampling", {
            "connector_id": connector.id, "connector": connector.impl,
            "notice": "Agents may read a few real rows at a time from this connector. The rows are sent to the LLM."})
    if tier == "T2":
        latest = db.scalar(select(Plan).where(Plan.run_id == run.id).order_by(Plan.version.desc()).limit(1))
        if latest is not None and latest.approved_at is not None:
            return Verdict(decision="allow", reason=f"Plan version {latest.version} is approved.")
        return Verdict(decision="deny", reason="The current plan has not been approved.")
    return _ask(db, run, action, {"args": args, "connector_id": connector and connector.id})


def _ask(db: Session, run: Run, kind: str, payload: dict) -> Verdict:
    previous = approvals.latest(db, run, kind, payload)
    if previous is not None and previous.decision == "rejected" and previous.decided_by != PLATFORM:
        return Verdict(decision="deny", reason="The user rejected this.", approval_id=previous.id)
    # Approval to sample is stored on the connector, so an old "yes" does not count after a reconnect.
    if previous is not None and previous.decision == "approved" and kind != "sampling":
        return Verdict(decision="allow", reason="The user approved exactly this.", approval_id=previous.id)
    approval = approvals.request(db, run, kind, payload)
    return Verdict(decision="needs_approval", reason="Waiting for the user.", approval_id=approval.id)
