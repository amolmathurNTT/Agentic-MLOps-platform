"""Starts a run and shows what happens. The worker and the agent service must be running.

python -m demo.run "Predict which customers will churn"
"""
import sys
import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.db.engine import platform_engine
from backend.db.models import AgentEvent, Approval, Project, Run
from backend.guardrails.approvals import ENDED, pending, questions
from backend.runtime import runs
from backend.settings import Settings, get_settings

from .connect import connect_demo


def show(event: AgentEvent) -> str:
    data = event.payload
    if event.kind == "handoff" and "stages" in data:
        return f"[{event.agent}] handoff: a plan with {len(data['stages'])} stages"
    detail = {"tool_call": lambda: f"{data['tool']} {data['args']}", "tool_result": lambda: f"{data['tool']}: {data['status']} {data['message']}",
              "thought_summary": lambda: data["text"], "error": lambda: data["error"],
              "handoff": lambda: "".join(f"\n    {key}: {value}" for key, value in data.items() if value)}[event.kind]()
    return f"[{event.agent}] {event.kind}: {detail}"


def describe(approval: Approval) -> str:
    data = approval.requested_payload
    if approval.kind == "deploy":
        return describe_model(data["args"])
    if approval.kind == "start_retrain":
        args, drift = data["args"], data["args"]["report"]["drift"]
        changed = ", ".join(c["column"] for c in drift["columns"] if c["drifted"]) or "none"
        return f"  Train version {args['version']} of {args['model']} again, with the same plan?\n  Changed columns: {changed}\n  {args['advice']['summary']}"
    if approval.kind != "plan":
        return f"  {data}"
    goal, graph = data["graph"]["goal"], data["graph"]
    lines = [f"  Version {data['version']}. Goal: {goal['objective']}",
             f"  Predict '{goal['target_column']}' in '{goal['table']}', measured by {goal['metric']}. {goal['error_costs']}",
             f"  Not used for training: {', '.join(graph['excluded_columns']) or 'nothing excluded'}", ""]
    for number, stage in enumerate(graph["stages"], 1):
        settings = ", ".join(f"{k}={v}" for k, v in stage["settings"].items())
        asks = " (asks you again)" if stage["needs_approval"] else ""
        lines.append(f"  {number}. {stage['key']:<14}{stage['description']}{asks}{f' [{settings}]' if settings else ''}")
    return "\n".join([*lines, "", f"  {graph['rationale']}"])


def describe_model(args: dict) -> str:
    replaces = f", replacing version {args['replaces_version']}" if args["replaces_version"] else ""
    lines = [f"  Put version {args['version']} of {args['model']} into use{replaces}?", f"  {args['summary']}",
             f"  Results on {args['test_rows']} rows that no model was trained on:"]
    names = {"candidate": "this model", "champion": "model in use", "baseline": "guessing"}
    for key, name in names.items():
        if key in args["scores"]:
            lines.append(f"    {name:<14}" + "  ".join(f"{m} {v:.2f}" for m, v in args["scores"][key].items()))
    return "\n".join([*lines, f"  It relies most on: {', '.join(c['column'] for c in args['most_useful_columns'])}"])


def main(text: str) -> None:
    settings = get_settings()
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    with sessions.begin() as db:
        connect_demo(settings, db)
        project = db.scalar(select(Project.id))
    follow(settings, sessions, runs.start(settings, sessions, project, text, "demo"))


def follow(settings: Settings, sessions: sessionmaker, run_id: UUID) -> None:
    """Show what happens in a run, and pass on questions and approvals."""
    last, asked, stage, quiet_since = 0, set(), None, time.monotonic()
    while time.monotonic() < quiet_since + 300:
        with sessions() as db:
            run = db.get_one(Run, run_id)
            events = db.scalars(select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.id > last).order_by(AgentEvent.id)).all()
            unanswered = [q for q in questions(db, run_id) if q.answer is None]
            approvals = [a for a in pending(db) if a.run_id == run_id and a.id not in asked]
        if run.current_stage not in (stage, None):
            stage, quiet_since = run.current_stage, time.monotonic()
            print(f"--- {stage}", flush=True)
        for event in events:
            last, quiet_since = event.id, time.monotonic()
            if event.payload.get("text") != "":  # the model said nothing, it only called a tool
                print(show(event), flush=True)
        for question in unanswered:
            print(f"\nQuestion: {question.text}")
            runs.reply(settings, sessions, question.id, input("Your answer: "), "demo")
        for question in approvals:
            asked.add(question.id)
            print(f"\nApproval needed: {question.kind}\n{describe(question)}")
            yes = input("Approve? [y/N] ").strip().lower() == "y"
            comment = "" if yes or question.kind != "plan" else input("What should change? (empty cancels the run) ")
            runs.answer(settings, sessions, question.id, yes, "demo", comment)
            quiet_since = time.monotonic()
        if run.status in ENDED:
            print(f"\nrun {run.status}, {run.steps_used} tool calls, cost ${run.budget_used:.2f}\n{run.message or ''}")
            return
        time.sleep(0.5)
    print("Nothing has happened for 5 minutes. Are the worker and the agent service running?")


if __name__ == "__main__":
    main(" ".join(sys.argv[1:]) or "Predict which customers will churn")
