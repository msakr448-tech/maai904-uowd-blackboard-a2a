"""Compatibility shim for the former linear routing pipeline.

The hard-coded sequence (FAQ -> supervisor -> two tasks -> one retry -> verify) has been replaced by knowledge
sources scheduled by the Blackboard Controller (see app/agents/inquiry.py and app/blackboard/controller.py).
The reusable evidence helpers now live in app/services/evidence.py and are re-exported here.
"""
from .evidence import *  # noqa: F401,F403
from .evidence import _faq, _safe_passage, _source, _recent  # noqa: F401


def chat(text, *, user=None, audience="visitor", session_id="", history=None, page=None, force_handoff=None):
    from .flows import chat as _chat
    return _chat(text, user=user, audience=audience, session_id=session_id, history=history, page=page)
