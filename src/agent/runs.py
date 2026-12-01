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
        "contents": [{"role": "user", "parts": [{"text": ticket}]}],
    })
    return run_id


def get(run_id):
    return table("runs").get(run_id)


def advance(run_id, deadline):
    row = get(run_id)
    row.pop("version", None)
    if row["status"] != "running":
        return row["status"]

    declarations, route, schemas = loop.discover(connect())
    model = Model()

    while row["status"] == "running":
        if time.time() >= deadline - 5:
            return "running"
        crash.current_run.set(run_id)
        t0 = time.monotonic()
        response, answer, _ = loop.step(
            model, prompt.SYSTEM, row["contents"], row["customer_id"], declarations, route, schemas
        )
        row["step"] += 1
        row["input_tokens"] += input_tokens(response)
        row["active_seconds"] += time.monotonic() - t0

        if answer is not None:
            row["answer"] = answer
            row["status"] = "done"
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
    raise NotImplementedError("runs.decide")


def waiting():
    return []
