"""Lightweight MCP request observability for ara-mcp (t437u). Logs method, protocol, client name/UA, tools/list size.
Never logs params/arguments/results/secrets or the request path."""
import logging, re

log = logging.getLogger("ara_mcp.obs")
_UA_CLEAN = re.compile(r"[^A-Za-z0-9 ._/;:()+,-]")


def _ua(ctx) -> str:
    try:
        req = getattr(ctx, "request", None)
        h = getattr(req, "headers", None)
        if h is None:
            return "-"
        return _UA_CLEAN.sub("?", str(h.get("user-agent", "-")))[:80]
    except Exception:
        return "?"


def _client(ctx) -> str:
    try:
        p = ctx.params or {}
        ci = p.get("clientInfo") or ((p.get("_meta") or {}).get("io.modelcontextprotocol/clientInfo")) or {}
        return _UA_CLEAN.sub("?", f"{ci.get('name', '-')}/{ci.get('version', '-')}")[:60]
    except Exception:
        return "?"


async def observe(ctx, call_next):
    method = getattr(ctx, "method", "?")
    try:
        result = await call_next(ctx)
    except Exception as exc:
        log.info("mcp method=%s proto=%s client=%s ua=%s ERROR=%s", method, getattr(ctx, "protocol_version", "?"),
                 _client(ctx), _ua(ctx), type(exc).__name__)
        raise
    try:
        extra = ""
        if method == "tools/list":
            tools = result.get("tools") if isinstance(result, dict) else getattr(result, "tools", None)
            names = [(t.get("name", "") if isinstance(t, dict) else getattr(t, "name", "")) for t in (tools or [])]
            nxt = result.get("nextCursor") if isinstance(result, dict) else getattr(result, "next_cursor", None)
            extra = f" tools={len(names)} ops_tools={sum(1 for n in names if n.split('_')[0] in ('comfy', 'tailscale', 'ssh'))} next={'yes' if nxt else 'no'} rtype={type(result).__name__}"
        log.info("mcp method=%s proto=%s client=%s ua=%s%s", method, getattr(ctx, "protocol_version", "?"), _client(ctx), _ua(ctx), extra)
    except Exception:
        pass
    return result


def install(mcp):
    mcp.middleware.append(observe)
