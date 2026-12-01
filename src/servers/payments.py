"""The payments server. YOURS. The refund rules live here, in the payments team's code."""
from src.mcp.server import Server, caller
from src.servers.seed import CHARGES, ORDERS
from src.store import table

server = Server("payments")
LIMIT_CENTS = 5000


def visible_order(order_id):
    if not caller():
        return None, {"error": "missing customer in request metadata"}
    order = ORDERS.get(order_id)
    if order is None:
        return None, {"error": f"no order {order_id}"}
    if order["customer_id"] != caller():
        return None, {"error": f"order {order_id} does not belong to this customer"}
    return order, None


def visible_charge(charge_id):
    if not caller():
        return None, {"error": "missing customer in request metadata"}
    charge = CHARGES.get(charge_id)
    if charge is None:
        return None, {"error": f"no charge {charge_id}"}
    _, err = visible_order(charge["order_id"])
    return (None, err) if err else (charge, None)


def refund(charge_id, amount_cents, reason, approved_by=None, limit=LIMIT_CENTS):
    charge, err = visible_charge(charge_id)
    if err:
        return err
    if charge["status"] != "captured":
        return {"error": f"charge {charge_id} is {charge['status']}, not captured"}
    if isinstance(amount_cents, bool) or amount_cents <= 0:
        return {"error": f"amount_cents must be positive, got {amount_cents}"}
    refundable = charge["amount_cents"] - charge.get("refunded_before_cents", 0)
    if amount_cents > refundable:
        return {"error": f"{amount_cents} cents exceeds refundable balance of {refundable} cents"}
    if limit is not None and amount_cents > limit:
        return {"error": f"{amount_cents} cents exceeds the {limit}-cent limit; needs approval"}
    if limit is None and (not approved_by or not approved_by.strip()):
        return {"error": "approved_by must not be empty"}
    key = f"refund:{charge_id}"
    row = {
        "id": key,
        "refund_id": f"ref_{charge_id}",
        "charge_id": charge_id,
        "amount_cents": int(amount_cents),
        "reason": reason,
        "approved_by": approved_by.strip() if approved_by else None,
    }
    if table("refunds").put_if_absent(row):
        return {**row, "repeated": False}
    return {**table("refunds").get(key), "repeated": True}


@server.tool("Charges on one of this customer's orders: charge_id, amount_cents, status, time.", read_only=True)
def get_charges(order_id: str) -> dict:
    _, err = visible_order(order_id)
    if err:
        return err
    return {"order_id": order_id, "charges": [c for c in CHARGES.values() if c["order_id"] == order_id]}


@server.tool("Refunds already made on a charge, including prior partial refunds.", read_only=True)
def get_refunds(charge_id: str) -> dict:
    charge, err = visible_charge(charge_id)
    if err:
        return err
    refunds = []
    if charge.get("refunded_before_cents"):
        refunds.append({"charge_id": charge_id, "amount_cents": charge["refunded_before_cents"], "prior": True})
    row = table("refunds").get(f"refund:{charge_id}")
    if row:
        refunds.append(row)
    return {"charge_id": charge_id, "refunded_before_cents": charge.get("refunded_before_cents", 0), "refunds": refunds}


@server.tool(
    "Refund up to 5000 cents on a captured charge. Refuses uncaptured, over-balance, over-limit, or other customers' charges.",
    destructive=True,
    idempotent=True,
)
def issue_refund(charge_id: str, amount_cents: int, reason: str) -> dict:
    return refund(charge_id, amount_cents, reason)


@server.tool(
    "Refund a charge a person has approved. For the approval path only.",
    destructive=True,
    idempotent=True,
)
def issue_approved_refund(charge_id: str, amount_cents: int, approved_by: str) -> dict:
    return refund(charge_id, amount_cents, "approved refund", approved_by=approved_by, limit=None)