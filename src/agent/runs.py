"""The orchestrator. YOURS. No durable-execution products: this is the part you are building.

A run is a row in table("runs"), rewritten after every step, so any invocation can continue
it. A refund over the limit is a row in table("approvals"): the run waits as data.

The given code calls these five functions; keep their names and what they return.
    start(ticket, customer_id) -> run_id
    advance(run_id, deadline)  -> status
    decide(approval_id, decision, by) -> the approval row
    waiting() -> approvals still waiting for a person
    get(run_id) -> the run row

The run row must hold at least: status, step, input_tokens, answer, ticket, customer_id,
and the contents. Status is one of: running, waiting, done, stopped:steps, stopped:tokens,
stopped:time (and, for the bonus, superseded).

Before each turn: crash.current_run.set(run_id). The kill switch and the model's recordings
both use it.
"""
import time, uuid

from src import crash
from src.agent import loop, prompt
from src.agent.model import Model, input_tokens
from src.agent.servers import connect
from src.store import table

MAX_STEPS, MAX_TOKENS, MAX_ACTIVE_SECONDS = 14, 60000, 120

# A tool your program runs, declared to the model like any other.
REQUEST_APPROVAL = {
    "name": "request_approval",
    "description": "Ask a person to approve a refund over 5000 cents. The run waits for the decision.",
    "parameters": {"type": "object", "properties": {
        "charge_id": {"type": "string"}, "amount_cents": {"type": "integer"}, "note": {"type": "string"}},
        "required": ["charge_id", "amount_cents", "note"]},
}


def start(ticket, customer_id):
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    table("runs").put({
        "id": run_id,
        "status": "running",
        "step": 0,
        "input_tokens": 0,
        "active_seconds": 0.0,
        "answer": None,
        "ticket": ticket,
        "customer_id": customer_id,
        "approval_id": None,
        "contents": [{"role": "user", "parts": [{"text": ticket}]}],
    })
    return run_id


def get(run_id):
    return table("runs").get(run_id)


def advance(run_id, deadline):
    crash.current_run.set(run_id)
    row = get(run_id)
    if not row:
        raise KeyError(f"no run {run_id}")
    row.pop("version", None)
    if row["status"] not in ("running", "waiting"):
        return row["status"]

    servers = connect()

    if row["status"] == "waiting":
        appr = table("approvals").get(row["approval_id"])
        if not appr or appr["decision"] == "waiting":
            return "waiting"
        outcome = {"approval_id": appr["id"], "decision": appr["decision"], "by": appr["by"]}
        if appr["decision"] == "approved":
            outcome["refund"] = servers["payments"].call_tool(
                "issue_approved_refund",
                {
                    "charge_id": appr["charge_id"],
                    "amount_cents": appr["amount_cents"],
                    "approved_by": appr["by"],
                },
                customer=row["customer_id"],
            )
        for part in row["contents"][-1].get("parts", []):
            if part.get("functionResponse", {}).get("name") == "request_approval":
                part["functionResponse"]["response"] = {"result": outcome}
        row["status"] = "running"
        row["approval_id"] = None
        table("runs").put(row)

    def request_approval(charge_id, amount_cents, note):
        if amount_cents <= 0:
            return {"error": f"amount_cents must be positive, got {amount_cents}"}
        approval_id = f"appr_{run_id}_{charge_id}"
        table("approvals").put_if_absent({
            "id": approval_id,
            "run_id": run_id,
            "customer_id": row["customer_id"],
            "charge_id": charge_id,
            "amount_cents": amount_cents,
            "note": note,
            "decision": "waiting",
            "by": None,
        })
        return {"approval_id": approval_id, "decision": "waiting"}

    declarations, route, schemas = loop.discover(
        servers, {"request_approval": (REQUEST_APPROVAL, request_approval)}
    )
    model = Model()

    while row["status"] == "running":
        if time.time() >= deadline - 5:
            return "running"
        crash.current_run.set(run_id)
        t0 = time.monotonic()
        response, answer, executed = loop.step(
            model, prompt.SYSTEM, row["contents"], row["customer_id"], declarations, route, schemas
        )
        row["step"] += 1
        row["input_tokens"] += input_tokens(response)
        row["active_seconds"] += time.monotonic() - t0

        approval_id = next(
            (out["approval_id"] for name, out in executed
             if name == "request_approval" and isinstance(out, dict) and "approval_id" in out),
            None,
        )
        if answer is not None:
            row["answer"] = answer
            row["status"] = "done"
        elif approval_id:
            row["status"] = "waiting"
            row["approval_id"] = approval_id
        elif row["step"] >= MAX_STEPS:
            row["status"] = "stopped:steps"
        elif row["input_tokens"] >= MAX_TOKENS:
            row["status"] = "stopped:tokens"
        elif row["active_seconds"] >= MAX_ACTIVE_SECONDS:
            row["status"] = "stopped:time"

        table("runs").put(row)

    return row["status"]


def decide(approval_id, decision, by):
    """Record "approved" or "declined" and who decided. A second decision changes nothing."""
    if decision not in ("approved", "declined"):
        return {"error": f"decision must be 'approved' or 'declined', got {decision!r}"}
    if not isinstance(by, str) or not by.strip():
        return {"error": "by must be a non-empty string"}
    approvals = table("approvals")
    row = approvals.get(approval_id)
    if not row:
        return {"error": f"no approval {approval_id}"}
    if row["decision"] != "waiting":
        return row
    updated = {k: v for k, v in row.items() if k != "version"}
    updated["decision"] = decision
    updated["by"] = by.strip()
    approvals.update_if(updated, row["version"])
    return approvals.get(approval_id)

def waiting():
    return [a for a in table("approvals").scan() if a.get("decision") == "waiting"]