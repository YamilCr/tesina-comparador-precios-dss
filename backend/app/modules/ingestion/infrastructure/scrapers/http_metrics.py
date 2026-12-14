"""HTTP request counts and header latency, without logging cookies or checkout IDs."""

from time import perf_counter

import aiohttp


def make_trace(metrics: dict) -> aiohttp.TraceConfig:
    trace = aiohttp.TraceConfig()

    async def start(session, context, params):
        context.started = perf_counter()

    async def end(session, context, params):
        context.headers_received = perf_counter()
        metrics["http_requests"] = metrics.get("http_requests", 0) + 1
        metrics["http_header_ms"] = round(
            metrics.get("http_header_ms", 0) + (perf_counter() - context.started) * 1000, 3
        )
        statuses = metrics.setdefault("http_statuses", {})
        status = str(params.response.status) if hasattr(params, "response") else "exception"
        statuses[status] = statuses.get(status, 0) + 1

    async def body(session, context, params):
        # aiohttp emits this after a complete read, before JSON/text decoding.
        # Bytes are decompressed body bytes, not compressed bytes on the wire.
        metrics["response_body_bytes"] = metrics.get("response_body_bytes", 0) + len(params.chunk)
        if hasattr(context, "headers_received"):
            metrics["http_body_ms"] = round(
                metrics.get("http_body_ms", 0) + (perf_counter() - context.headers_received) * 1000,
                3,
            )

    trace.on_request_start.append(start)
    trace.on_request_end.append(end)
    trace.on_request_exception.append(end)
    trace.on_response_chunk_received.append(body)
    return trace
