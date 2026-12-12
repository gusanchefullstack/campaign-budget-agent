"""Thin Claude client: structured JSON output, on-disk response cache, usage log.

Every real API call appends one line to runs/usage.jsonl; the usage report is
generated from that log. Cached responses are replayed without a call and are
logged with cached=true so the report can separate billed from replayed calls.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import anthropic

ROOT = Path(__file__).resolve().parent


def _load_env_file() -> None:
    """Load KEY=VALUE lines from .env.local (code/ or repo root) without overriding the real env."""
    for p in (ROOT / ".env.local", ROOT.parent / ".env.local"):
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()

CACHE_DIR = ROOT / "runs" / "llm_cache"
USAGE_LOG = ROOT / "runs" / "usage.jsonl"

MODEL = os.environ.get("CAMPAIGN_AGENT_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("CAMPAIGN_AGENT_EFFORT", "low")

_lock = threading.Lock()
_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=4)
    return _client


def _key(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def set_run(name: str) -> Path:
    """Route the usage log to runs/<name>/usage.jsonl for this process."""
    global USAGE_LOG
    USAGE_LOG = ROOT / "runs" / name / "usage.jsonl"
    return USAGE_LOG


def _log(rec: dict) -> None:
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with _lock, open(USAGE_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def _prepare(purpose, case_id, system, content, schema, max_tokens=4000, model=None, effort=None):
    model = model or MODEL
    effort = effort or EFFORT
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    payload = {"model": model, "effort": effort, "system": system, "content": content, "schema": schema}
    params = dict(
        model=model,
        max_tokens=max_tokens,
        # Stable system prompt first so the shared prefix is cache-eligible across cases.
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    return _key(payload), params, model


def _digest(result) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()


def _cached(key):
    """Replay a saved response. Entries written since the integrity change carry the model, request id,
    time and a hash of the result; a hash mismatch means the file was edited after the API answered."""
    f = CACHE_DIR / f"{key}.json"
    if not f.exists():
        return None
    d = json.loads(f.read_text())
    meta = d.get("meta")
    if meta and meta.get("result_sha256") != _digest(d["result"]):
        raise RuntimeError(f"cache entry {key[:12]} was modified after it was written (hash mismatch)")
    return d["result"]


def _finish(key, purpose, case_id, model, msg, *, batch: bool, request_id=None) -> dict:
    u = msg.usage
    _log({"ts": time.time(), "purpose": purpose, "case_id": case_id, "model": model, "cached": False, "batch": batch,
          "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
          "cache_read_input_tokens": u.cache_read_input_tokens or 0,
          "cache_creation_input_tokens": u.cache_creation_input_tokens or 0,
          "stop_reason": msg.stop_reason, "request_id": request_id})
    if msg.stop_reason not in ("end_turn", "stop_sequence"):
        raise RuntimeError(f"{purpose}/{case_id}: stop_reason={msg.stop_reason}")
    result = json.loads("".join(b.text for b in msg.content if b.type == "text"))
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    meta = {"model": model, "purpose": purpose, "case_id": case_id, "request_id": request_id, "batch": batch,
            "written_at": time.time(), "result_sha256": _digest(result)}
    (CACHE_DIR / f"{key}.json").write_text(json.dumps({"payload_key": key, "result": result, "meta": meta}))
    return result


def _log_cached(purpose, case_id, model):
    _log({"ts": time.time(), "purpose": purpose, "case_id": case_id, "model": model, "cached": True, "batch": False,
          **{k: 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}})


def call_json(*, purpose: str, case_id: str | None, system: str, content: list | str, schema: dict,
              max_tokens: int = 4000, model: str | None = None, effort: str | None = None) -> dict:
    """One synchronous structured-output call. Returns the parsed JSON object."""
    key, params, model = _prepare(purpose, case_id, system, content, schema, max_tokens, model, effort)
    hit = _cached(key)
    if hit is not None:
        _log_cached(purpose, case_id, model)
        return hit
    resp = client().messages.create(**params)
    return _finish(key, purpose, case_id, model, resp, batch=False, request_id=resp._request_id)


def call_json_batch(calls: list[dict], poll_s: int = 30, label: str = "batch") -> list[dict]:
    """Run many call_json(**kwargs) through the Message Batches API (50% price).

    Cached calls are answered locally; the rest go in one batch. Requests that error or
    expire in the batch are retried once synchronously so no case is silently dropped.
    """
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    prepared = [(c, *_prepare(c["purpose"], c["case_id"], c["system"], c["content"], c["schema"],
                              c.get("max_tokens", 4000), c.get("model"), c.get("effort"))) for c in calls]
    results: dict[int, dict] = {}
    pending = {}
    for i, (c, key, params, model) in enumerate(prepared):
        hit = _cached(key)
        if hit is not None:
            _log_cached(c["purpose"], c["case_id"], model)
            results[i] = hit
        else:
            pending[f"r{i}"] = i
    if pending:
        batch = client().messages.batches.create(requests=[
            Request(custom_id=cid, params=MessageCreateParamsNonStreaming(**prepared[i][2])) for cid, i in pending.items()])
        print(f"  [{label}] submitted batch {batch.id} with {len(pending)} requests ({len(results)} cached)", flush=True)
        while True:
            b = client().messages.batches.retrieve(batch.id)
            if b.processing_status == "ended":
                break
            rc = b.request_counts
            print(f"  [{label}] processing={rc.processing} succeeded={rc.succeeded} errored={rc.errored}", flush=True)
            time.sleep(poll_s)
        retry = []
        for r in client().messages.batches.results(batch.id):
            i = pending[r.custom_id]
            c, key, _, model = prepared[i]
            if r.result.type == "succeeded":
                try:
                    results[i] = _finish(key, c["purpose"], c["case_id"], model, r.result.message, batch=True,
                                         request_id=f"{batch.id}/{r.custom_id}")
                except Exception as e:  # truncated/invalid output: retry synchronously
                    print(f"  [{label}] {c['case_id']}: {e}; retrying sync", flush=True)
                    retry.append(i)
            else:
                print(f"  [{label}] {c['case_id']}: batch result {r.result.type}; retrying sync", flush=True)
                retry.append(i)
        for i in retry:
            c = prepared[i][0]
            results[i] = call_json(**c)
    return [results[i] for i in range(len(calls))]
