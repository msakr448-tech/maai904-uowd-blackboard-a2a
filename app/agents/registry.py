"""Builds the agent society and registers every agent on this process's A2A registry.

* The Blackboard is registered locally only in single-process mode. When BLACKBOARD_A2A_BASE is set it runs as an
  independent server and every agent reaches it over HTTP.
* Two problem domains are installed: `inquiry` (UOWD SmartAssist) and `cardio` (the reference scenario of the brief).
"""
from __future__ import annotations

from ..a2a.server import REGISTRY
from ..blackboard.agent import BlackboardAgent
from ..config import settings
from ..services.departments import all_departments
from . import cardio, governance, inquiry, observers, supervisor, website, workflows
from .frameworks.crew import ClinicalBriefCrew

_built = False


def build() -> None:
    global _built
    if _built:
        return
    if not settings.blackboard_a2a_base:
        REGISTRY.register(BlackboardAgent())
    # ---- UOWD SmartAssist knowledge sources
    for cls in (inquiry.ContextAgent, inquiry.SafetyAgent, inquiry.FAQAgent, inquiry.IntentRouterAgent,
                inquiry.QueryRewriterAgent, inquiry.LinkAgent, inquiry.ComposerAgent, inquiry.VerifierAgent,
                inquiry.EscalationAgent, governance.RiskReviewAgent, supervisor.SupervisorAgent,
                website.WebsiteKnowledgeAgent):
        REGISTRY.register(cls())
    for dep in all_departments():
        REGISTRY.register(inquiry.DepartmentAgent(dep))
    # ---- Reference scenario from the brief (patient cardiovascular risk assessment)
    for cls in (cardio.MonitoringAgent, cardio.RiskAssessmentAgent, cardio.MedicalKnowledgeAgent,
                cardio.DiagnosisAgent, cardio.RecommendationAgent, ClinicalBriefCrew):
        REGISTRY.register(cls())
    # ---- Pub/Sub observers
    for cls in (workflows.TicketStatusAgent, observers.KnowledgeGapAgent, observers.TelemetryAgent):
        REGISTRY.register(cls())
    if settings.legacy_features:  # archived biometric / document modules (not part of the upgraded architecture)
        from . import campus, vision
        for cls in (workflows.AccountRecoveryAgent, workflows.IdentityCardAgent, workflows.DocumentIntentAgent,
                    workflows.AppointmentAgent, campus.FeePlanAgent, campus.TimetableAgent, campus.DocumentRequestAgent,
                    campus.LostFoundAgent, campus.EligibilityAgent, campus.VisaChecklistAgent, vision.OCRAgent,
                    vision.LivenessAgent, vision.FaceMatchAgent, workflows.IdentityVerificationAgent,
                    vision.ForensicsAgent, vision.RegistryRecordsAgent, vision.VLMAgent, workflows.DocumentVerificationAgent,
                    observers.NotificationAgent):
            REGISTRY.register(cls())
    _built = True
