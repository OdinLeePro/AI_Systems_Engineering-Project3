"""The loop. YOURS. No agent frameworks."""
from src.agent.model import calls_in, text_in, turn_of

ALLOWED = {
    "find_order",
    "search_orders",
    "get_order_history",
    "get_charges",
    "get_refunds",
    "issue_refund",
}
TYPES = {"integer": int, "number": (int, float), "boolean": bool, "string": str, "array": list}


def discover(servers, local_tools=None):
    """Discover tools via tools/list, filter by ALLOWED, and include local orchestrator tools."""
    declarations, route, schemas = [], {}, {}
    for client in servers.values():
        for tool in client.list_tools():
            name = tool["name"]
            if name not in ALLOWED:
                continue
            declarations.append({
                "name": name,
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            })
            route[name] = client
            schemas[name] = tool["inputSchema"]
    for decl, fn in (local_tools or {}).values():
        declarations.append(decl)
        route[decl["name"]] = fn
        schemas[decl["name"]] = decl["parameters"]
    return declarations, route, schemas


def check_args(args, schema):
    if not isinstance(args, dict):
        return "arguments must be an object"
    props = schema.get("properties", {})
    missing = [k for k in schema.get("required", []) if k not in args]
    unknown = [k for k in args if k not in props]
    if missing:
        return f"missing argument(s): {', '.join(missing)}"
    if unknown:
        return f"unknown argument(s): {', '.join(unknown)}"
    for k, v in args.items():
        expected = props[k]["type"]
        if expected == "integer":
            if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, float) and v.is_integer())):
                return f"{k} must be integer, got {type(v).__name__}"
        elif expected == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return f"{k} must be number, got {type(v).__name__}"
        elif not isinstance(v, TYPES[expected]):
            return f"{k} must be {expected}, got {type(v).__name__}"
    return None


def coerce_ints(args, schema):
    props = schema.get("properties", {})
    return {
        k: int(v) if props[k]["type"] == "integer" and isinstance(v, float) else v
        for k, v in args.items()
    }


def step(model, system, contents, customer_id, declarations, route, schemas):
    """Run one model turn and any tool calls it requests. Returns (response, answer, executed)."""
    response = model.generate(system, contents, declarations)
    turn = turn_of(response)
    contents.append(turn)
    calls = calls_in(turn)
    if not calls:
        return response, text_in(turn), []

    parts, executed = [], []
    for call in calls:
        name, args = call["name"], call["args"] or {}
        if name not in schemas:
            out = {"error": f"tool '{name}' is not declared or allowed"}
        else:
            err = check_args(args, schemas[name])
            if err:
                out = {"error": f"invalid call to {name}: {err}"}
            else:
                clean_args = coerce_ints(args, schemas[name])
                target = route[name]
                try:
                    out = target(**clean_args) if callable(target) else target.call_tool(
                        name, clean_args, customer=customer_id
                    )
                except Exception as e:
                    out = {"error": str(e)}
        parts.append({"functionResponse": {"name": name, "response": {"result": out}}})
        executed.append((name, out))

    contents.append({"role": "user", "parts": parts})
    return response, None, executed