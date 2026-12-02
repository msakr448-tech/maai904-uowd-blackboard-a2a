"""Public UOWD website evidence provider. Data comes only from successfully fetched pages
(see scripts/ingest_uowd_pages.py); a URL catalogue alone never counts as page content."""
from ..services import evidence as ev
from .base import KnowledgeSource, skill


class WebsiteKnowledgeAgent(KnowledgeSource):
    name = "website_knowledge_agent"
    description = "Knowledge role: searches captured, approved public website page excerpts and supplies URL provenance."
    role = "knowledge"
    priority = 30
    trigger = {"requires": ["dept_route"], "absent": ["web_evidence", "faq_match"], "epoch_scoped": True,
               "contains": {"topic": "dept_route", "path": "mode", "value": "single"}}
    skills = [skill("website_research", "Research public website pages", "Read source-captured page text", ["website", "rag"]),
              skill("research", "Research task", "Delegated research task (writes task_<id>_result)", ["a2a"])]
    uses_models = ["BM25/TF-IDF over captured pages", "llm(fast): evidence selection (optional)"]

    def _search(self, query: str, audience: str, pid: str) -> tuple[list[dict], str]:
        hits = self.models.kb.search_pages(query, audience=audience, k=3)
        passages = [{"id": p["id"], "question": p["title"], "answer": p["text"], "department": p["department"],
                     "url": p["url"], "source": p["url"], "verified": p.get("verified", False),
                     "review_date": p.get("fetched_at", ""), "source_type": "public_web_page", "score": round(score, 4)}
                    for p, score in hits]
        return ev.rank_evidence(passages, query, audience, pid, self.name)

    def activate(self, pid: str, epoch: int) -> dict:
        if not self.models.kb.pages:
            return {"note": "no captured website pages available (run scripts/ingest_uowd_pages.py)"}
        ctx = self.data(pid, "context")
        variant = self.data(pid, "query_variant") if epoch > 0 else None
        query = (variant or {}).get("query") or ctx["standalone"]
        passages, reasoning = self._search(query, ctx["audience"], pid)
        best = passages[0]["score"] if passages else 0.0
        self.revise(pid, "knowledge", "web_evidence", {"query": query, "passages": passages, "best_score": best,
                                                       "reasoning_method": reasoning, "source_type": "website"}, best)
        return {"note": f"{len(passages)} page excerpts best={best:.2f}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action not in ("research", "website_research"):
            return super().serve(action, data, context_id)
        pid, task_id = data["problem_id"], data.get("task_id", "W")
        aud = data.get("audience", "visitor")
        passages, reasoning = self._search(data["query"], aud, pid)
        safe = ev.safe_passage(passages, aud, data["query"])
        result = {"task_id": task_id, "agent": self.name, "query": data["query"], "reasoning_method": reasoning,
                  "passages": passages, "best_score": passages[0]["score"] if passages else 0.0, "source_type": "website",
                  "admissible_id": safe["id"] if safe else None}
        self.revise(pid, "knowledge", f"task_{task_id}_result", result, result["best_score"])
        return result
