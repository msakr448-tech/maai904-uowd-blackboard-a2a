"""LLM path without Ollama: a fake model that invents content must be caught by the verifier, which rejects the draft
(kept on the board) and asks the composer - through a Blackboard request - for an extractive answer."""
from app.a2a.client import A2AClient
from app.models.hub import HUB
from app.services import flows


def test_unsupported_llm_draft_is_rejected_and_recomposed(monkeypatch):
    llm = HUB.llm

    def fake_generate_json(system, prompt, **kw):
        if kw.get("stage") == "composer_agent":
            return {"answer": "Absolutely! Our wizard council grants instant dragon permits every full moon.", "steps": [],
                    "citations": [1]}
        return None
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "generate_json", fake_generate_json)
    monkeypatch.setattr(llm, "generate", lambda *a, **k: None)
    r = flows.chat("what time does the library open on sunday", user=None, session_id="llm-test")
    entries = A2AClient("console").send("blackboard", {"action": "get_snapshot", "problem_id": r["problem_id"]})["entries"]
    drafts = sorted([e for e in entries if e["topic"] == "answer_draft"], key=lambda e: e["version"])
    assert drafts[0]["data"]["used_llm"] is True and drafts[0]["status"] in ("rejected", "superseded")
    assert any(e["topic"] == "request:answer_draft" and e["status"] == "fulfilled" for e in entries)
    assert drafts[-1]["data"]["used_llm"] is False and drafts[-1]["data"].get("regenerated") == "extractive"
    assert "dragon" not in r["answer"] and r["citations"][0]["id"].startswith("LIB")
    assert r["epochs"] == 2
