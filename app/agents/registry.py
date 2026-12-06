"""Builds the agent society and registers every agent on this process's A2A registry.

* The Blackboard is registered locally only in single-process mode. When BLACKBOARD_A2A_BASE is set it runs as an
  independent server and every agent reaches it over HTTP.
* Two problem domains are installed: `inquiry` (UOWD SmartAssist) and `academic` (student academic early warning).
"""
from __future__ import annotations

from ..a2a.server import REGISTRY
from ..blackboard.agent import BlackboardAgent
from ..config import settings
from ..services.departments import all_departments
from . import academic, governance, inquiry, observers, supervisor, website, workflows
from .frameworks.crew import AdvisorBriefCrew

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
    # ---- Academic early warning (students at risk of not progressing)
    for cls in (academic.EngagementMonitorAgent, academic.AcademicRiskAgent, academic.AcademicPolicyAgent,
                academic.AcademicStandingAgent, academic.InterventionAgent, AdvisorBriefCrew):
        REGISTRY.register(cls())
    # ---- Pub/Sub observers
    for cls in (workflows.TicketStatusAgent, observers.KnowledgeGapAgent, observers.TelemetryAgent):
        REGISTRY.register(cls())
    if settings.id_verification:  # ID-card and document verification (identity / document problems)
        from . import vision
        for cls in (vision.OCRAgent, vision.LivenessAgent, vision.FaceMatchAgent, workflows.IdentityVerificationAgent,
                    vision.ForensicsAgent, vision.RegistryRecordsAgent, vision.VLMAgent, workflows.DocumentVerificationAgent):
            REGISTRY.register(cls())
        from . import graduation  # Verification centre: employer graduation verification with graduate consent
        for cls in (graduation.ConsentAgent, graduation.GraduationRecordsAgent, graduation.GraduationReplyAgent):
            REGISTRY.register(cls())
    if settings.legacy_features:  # other archived modules (not part of the upgraded architecture)
        from . import campus
        for cls in (workflows.AccountRecoveryAgent, workflows.IdentityCardAgent, workflows.DocumentIntentAgent,
                    workflows.AppointmentAgent, campus.FeePlanAgent, campus.TimetableAgent, campus.DocumentRequestAgent,
                    campus.LostFoundAgent, campus.EligibilityAgent, campus.VisaChecklistAgent, observers.NotificationAgent):
            REGISTRY.register(cls())
    _built = True
