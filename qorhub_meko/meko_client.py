"""Streamable HTTP MCP client for Meko Cloud plus deterministic offline mock."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx


class MekoError(RuntimeError):
    """Raised when a Meko MCP call fails or returns an error payload."""


@dataclass
class MCPTraceEvent:
    tool: str
    agent_id: str | None
    datapack_id: str
    duration_ms: int
    ok: bool
    summary: dict[str, Any] = field(default_factory=dict)


def _parse_mcp_body(raw_body: str) -> dict[str, Any]:
    text = raw_body.strip()
    if not text:
        return {}
    if text.startswith("{"):
        return json.loads(text)
    events: list[Any] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                try:
                    events.append(json.loads(payload))
                except json.JSONDecodeError:
                    events.append({"raw": payload})
    if not events:
        return {"raw": text[:400]}
    last = events[-1]
    return last if isinstance(last, dict) else {"result": last}


class MekoMCPClient:
    """Live Streamable HTTP client for Meko Cloud MCP (JSON-RPC 2.0)."""

    def __init__(
        self,
        api_key: str,
        mcp_url: str = "https://mcp.mekodata.ai/mcp",
        datapack_id: str = "63653f67-22b0-4fc8-89dc-a2b10ee1111d",
        timeout_s: float = 30.0,
    ) -> None:
        if not api_key:
            raise ValueError("MEKO_API_KEY is required for live MekoMCPClient")
        self._api_key = api_key
        self.mcp_url = mcp_url
        self.datapack_id = datapack_id
        self.mode = "live"
        self._req_id = 0
        self._session_id: str | None = None
        self._initialized = False
        self._http = httpx.Client(timeout=timeout_s)
        self.trace: list[MCPTraceEvent] = []

    def close(self) -> None:
        self._http.close()

    def clear_trace(self) -> None:
        self.trace.clear()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._api_key}",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._req_id += 1
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
        }
        if params is not None:
            body["params"] = params
        resp = self._http.post(self.mcp_url, headers=self._headers(), json=body)
        if resp.status_code >= 400:
            raise MekoError(f"Meko HTTP {resp.status_code} on {method}: {resp.text[:300]}")
        sid = resp.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        parsed = _parse_mcp_body(resp.text)
        if "error" in parsed:
            raise MekoError(f"Meko JSON-RPC error on {method}: {parsed['error']}")
        return parsed

    def initialize(self) -> dict[str, Any]:
        if self._initialized:
            return {"status": "already_initialized"}
        init_res = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "qorhub-meko-audit", "version": "0.2.0"},
            },
        )
        try:
            self._http.post(
                self.mcp_url,
                headers=self._headers(),
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
        except httpx.HTTPError:
            pass
        self._initialized = True
        return init_res.get("result", {})

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        trace_summary: dict[str, Any] | None = None,
    ) -> Any:
        if not self._initialized:
            self.initialize()
        t0 = time.perf_counter()
        ok = True
        parsed_payload: Any = None
        try:
            res = self._rpc("tools/call", {"name": name, "arguments": arguments})
            result_obj = res.get("result", {})
            content = result_obj.get("content", [])
            if content and isinstance(content, list) and content[0].get("type") == "text":
                raw_text = content[0].get("text", "")
                try:
                    parsed_payload = json.loads(raw_text)
                except json.JSONDecodeError:
                    parsed_payload = raw_text
            else:
                parsed_payload = result_obj
            if isinstance(parsed_payload, dict) and parsed_payload.get("error"):
                ok = False
                raise MekoError(f"Meko tool {name} returned error: {parsed_payload}")
            return parsed_payload
        except Exception:
            ok = False
            raise
        finally:
            dt_ms = int((time.perf_counter() - t0) * 1000)
            summary = dict(trace_summary or {})
            if isinstance(parsed_payload, dict):
                if "content_hash" in parsed_payload:
                    summary["content_hash"] = parsed_payload["content_hash"]
                if "artifact_id" in parsed_payload:
                    summary["artifact_id"] = parsed_payload["artifact_id"]
                if "id" in parsed_payload and name == "conversation_create":
                    summary["conversation_id"] = parsed_payload["id"]
                if "results" in parsed_payload and isinstance(parsed_payload["results"], list):
                    summary["count"] = len(parsed_payload["results"])
                    if name == "memory_add" and parsed_payload["results"]:
                        summary["memory_id"] = parsed_payload["results"][0].get("id")
                if "memories" in parsed_payload and isinstance(parsed_payload["memories"], list):
                    summary["count"] = len(parsed_payload["memories"])
            self.trace.append(
                MCPTraceEvent(
                    tool=name,
                    agent_id=arguments.get("agent_id"),
                    datapack_id=arguments.get("datapack_id") or self.datapack_id,
                    duration_ms=dt_ms,
                    ok=ok,
                    summary=summary,
                )
            )

    def conversation_create(
        self,
        title: str,
        *,
        agent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "title": title,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        if metadata:
            args["metadata"] = json.dumps(metadata)
        return self.call_tool("conversation_create", args, trace_summary={"title": title})

    def memory_add(
        self,
        text: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "text": text,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        if run_id:
            args["run_id"] = run_id
        if metadata is not None:
            args["metadata"] = json.dumps(metadata, sort_keys=True)
        return self.call_tool(
            "memory_add",
            args,
            trace_summary={"text_preview": text[:90]},
        )

    def memory_promote(
        self,
        memory_ids: list[str],
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "memory_ids": memory_ids,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool(
            "memory_promote",
            args,
            trace_summary={"promoted_count": len(memory_ids)},
        )

    def memory_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 10,
        run_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "query": query,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
            "limit": limit,
        }
        if agent_id:
            args["agent_id"] = agent_id
        if run_id:
            args["run_id"] = run_id
        return self.call_tool(
            "memory_search",
            args,
            trace_summary={"query": query[:80]},
        )

    def memory_get_all(
        self,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        promoted: bool | None = None,
        page: int = 1,
        page_size: int = 25,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
            "page": page,
            "page_size": page_size,
        }
        if agent_id:
            args["agent_id"] = agent_id
        if promoted is not None:
            args["promoted"] = promoted
        return self.call_tool("memory_get_all", args)

    def context_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 8,
        force_source: str = "memory",
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "query": query,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
            "limit": limit,
            "force_source": force_source,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool(
            "context_search",
            args,
            trace_summary={"query": query[:80], "force_source": force_source},
        )

    def knowledgebase_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 4,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "query": query,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
            "limit": limit,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool(
            "knowledgebase_search",
            args,
            trace_summary={"query": query[:80]},
        )

    def knowledgebase_upload_document(
        self,
        filename: str,
        content_bytes: bytes,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        digest = hashlib.sha256(content_bytes).hexdigest()
        head_b64 = base64.b64encode(content_bytes[:3072]).decode("ascii")
        args: dict[str, Any] = {
            "filename": filename,
            "size": len(content_bytes),
            "content_hash": digest,
            "content_head_base64": head_b64,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        init_res = self.call_tool("knowledgebase_upload_document", args, trace_summary={"filename": filename})
        if isinstance(init_res, dict) and not init_res.get("already_uploaded") and init_res.get("url") and init_res.get("fields"):
            s3_resp = self._http.post(
                init_res["url"],
                data=init_res["fields"],
                files={"file": (filename, content_bytes, "text/markdown")},
            )
            if s3_resp.status_code >= 300:
                raise MekoError(f"S3 presigned upload failed with HTTP {s3_resp.status_code}")
        return init_res

    def knowledgebase_document_status(
        self,
        document_key: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "document_key": document_key,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool("knowledgebase_document_status", args)

    def artifact_put(
        self,
        filename: str,
        content_bytes: bytes,
        conversation_id: str,
        *,
        content_type: str = "application/json",
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "filename": filename,
            "content_base64": base64.b64encode(content_bytes).decode("ascii"),
            "content_type": content_type,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool(
            "artifact_put",
            args,
            trace_summary={"filename": filename, "size_bytes": len(content_bytes)},
        )

    def artifact_get(
        self,
        content_hash: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "content_hash": content_hash,
            "conversation_id": conversation_id,
            "datapack_id": datapack_id or self.datapack_id,
        }
        if agent_id:
            args["agent_id"] = agent_id
        return self.call_tool(
            "artifact_get",
            args,
            trace_summary={"content_hash": content_hash},
        )

    def datapack_describe(
        self,
        conversation_id: str,
        *,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        return self.call_tool(
            "datapack_describe",
            {
                "datapack_id": datapack_id or self.datapack_id,
                "conversation_id": conversation_id,
                "include_status": True,
            },
        )


def _load_local_policy_chunks() -> list[dict[str, Any]]:
    policy_path = Path(__file__).resolve().parent.parent / "docs" / "qorhub-release-policy.md"
    if not policy_path.is_file():
        return []
    raw = policy_path.read_text(encoding="utf-8")
    sections = [s.strip() for s in raw.split("\n## ") if s.strip()]
    chunks: list[dict[str, Any]] = []
    for idx, sec in enumerate(sections):
        header = sec.splitlines()[0].lstrip("# ").strip()
        chunks.append(
            {
                "id": f"mock-kb-chunk-{idx + 1}",
                "document_id": "mock-qorhub-release-policy-doc",
                "chunk_text": f"Section: QorHub Fail-Closed Release Gate Policy (v1.0) > {header}\n\n{sec}",
                "match_type": "semantic",
                "rerank_score": 0.99,
            }
        )
    return chunks


class MockMekoClient:
    """Deterministic in-memory Meko MCP mock for offline CI and local judges without an API key."""

    def __init__(self, datapack_id: str = "mock-qorhub-audit-memory") -> None:
        self.datapack_id = datapack_id
        self.mcp_url = "mock://meko-local"
        self.mode = "mock"
        self._memories: list[dict[str, Any]] = []
        self._promoted_ids: set[str] = set()
        self._artifacts: dict[str, dict[str, Any]] = {}
        self._kb_chunks: list[dict[str, Any]] = _load_local_policy_chunks()
        self.trace: list[MCPTraceEvent] = []

    def close(self) -> None:
        return None

    def clear_trace(self) -> None:
        self.trace.clear()

    def initialize(self) -> dict[str, Any]:
        return {"serverInfo": {"name": "Mock Meko MCP", "version": "offline-1.1"}}

    def _record(
        self,
        tool: str,
        agent_id: str | None,
        summary: dict[str, Any] | None = None,
        ok: bool = True,
    ) -> None:
        self.trace.append(
            MCPTraceEvent(
                tool=tool,
                agent_id=agent_id,
                datapack_id=self.datapack_id,
                duration_ms=1,
                ok=ok,
                summary=summary or {},
            )
        )

    def conversation_create(
        self,
        title: str,
        *,
        agent_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        cid = uuid.uuid4().hex
        self._record("conversation_create", agent_id, {"conversation_id": cid, "title": title})
        return {"id": cid, "title": title, "agent_id": agent_id or "meko_agent"}

    def memory_add(
        self,
        text: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        mid = str(uuid.uuid4())
        entry = {
            "id": mid,
            "memory": text,
            "data": text,
            "agent_id": agent_id or "meko_agent",
            "conversation_id": conversation_id,
            "run_id": run_id or conversation_id,
            "metadata": dict(metadata or {}),
            "promoted": False,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        self._memories.append(entry)
        self._record("memory_add", agent_id, {"memory_id": mid, "text_preview": text[:90]})
        return {"results": [{"id": mid, "memory": text, "event": "ADD"}]}

    def memory_promote(
        self,
        memory_ids: list[str],
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        for mid in memory_ids:
            self._promoted_ids.add(mid)
            for row in self._memories:
                if row["id"] == mid:
                    row["promoted"] = True
        self._record("memory_promote", agent_id, {"promoted_count": len(memory_ids)})
        return {"promoted": memory_ids, "count": len(memory_ids)}

    def memory_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 10,
        run_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        terms = [t.lower() for t in query.split() if len(t) >= 2]
        scored: list[tuple[int, dict[str, Any]]] = []
        for row in self._memories:
            if agent_id and row["agent_id"] != agent_id:
                continue
            hay = (row["memory"] + " " + json.dumps(row["metadata"])).lower()
            score = sum(1 for term in terms if term in hay)
            if score > 0:
                scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        results = [dict(r, score=round(s / max(len(terms), 1), 3)) for s, r in scored[:limit]]
        self._record("memory_search", agent_id, {"query": query[:80], "count": len(results)})
        return {"results": results}

    def memory_get_all(
        self,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        promoted: bool | None = None,
        page: int = 1,
        page_size: int = 25,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        rows = [
            r
            for r in self._memories
            if (not agent_id or r["agent_id"] == agent_id)
            and (promoted is None or bool(r.get("promoted")) == promoted)
        ]
        rows = list(reversed(rows))
        start = (page - 1) * page_size
        slice_rows = rows[start : start + page_size]
        self._record("memory_get_all", agent_id, {"count": len(slice_rows)})
        return {"memories": slice_rows, "total": len(rows), "page": page, "page_size": page_size}

    def context_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 8,
        force_source: str = "memory",
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        mem = self.memory_search(query, conversation_id, agent_id=agent_id, limit=limit)
        self._record("context_search", agent_id, {"query": query[:80], "count": len(mem["results"])})
        return {"memory": mem["results"], "results": mem["results"]}

    def knowledgebase_search(
        self,
        query: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        limit: int = 4,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        terms = [t.lower() for t in query.split() if len(t) >= 3]
        scored: list[tuple[int, dict[str, Any]]] = []
        for ch in self._kb_chunks:
            hay = ch["chunk_text"].lower()
            score = sum(1 for t in terms if t in hay)
            scored.append((score, ch))
        scored.sort(key=lambda item: item[0], reverse=True)
        hits = [
            dict(ch, rerank_score=round(min(0.999, 0.72 + 0.05 * sc), 4))
            for sc, ch in scored[:limit]
        ]
        self._record("knowledgebase_search", agent_id, {"query": query[:80], "count": len(hits)})
        return {"results": hits, "count": len(hits)}

    def artifact_put(
        self,
        filename: str,
        content_bytes: bytes,
        conversation_id: str,
        *,
        content_type: str = "application/json",
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        digest = hashlib.sha256(content_bytes).hexdigest()
        aid = str(uuid.uuid4())
        record = {
            "artifact_id": aid,
            "content_hash": digest,
            "filename": filename,
            "content_type": content_type,
            "size_bytes": len(content_bytes),
            "stored_in": "mock",
            "content_base64": base64.b64encode(content_bytes).decode("ascii"),
        }
        self._artifacts[digest] = record
        self._record("artifact_put", agent_id, {"filename": filename, "content_hash": digest})
        return {k: v for k, v in record.items() if k != "content_base64"}

    def artifact_get(
        self,
        content_hash: str,
        conversation_id: str,
        *,
        agent_id: str | None = None,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        record = self._artifacts.get(content_hash)
        if not record:
            self._record("artifact_get", agent_id, {"content_hash": content_hash}, ok=False)
            raise MekoError(f"Artifact not found for content_hash={content_hash}")
        self._record("artifact_get", agent_id, {"content_hash": content_hash})
        return dict(record)

    def datapack_describe(
        self,
        conversation_id: str,
        *,
        datapack_id: str | None = None,
    ) -> dict[str, Any]:
        return {"datapack_id": self.datapack_id, "name": "mock-qorhub-audit-memory", "mode": "mock"}
