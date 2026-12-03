"""Regressions found by running the live system: verifier permissions and keyword routing."""
from app.blackboard import acl
from app.services import evidence


def test_verifier_may_record_its_evidence_route_hypothesis():
    # the verifier writes an `evidence_route` hypothesis when the evidence points to another department
    assert "hypothesis" in acl.POLICIES["verifier_agent"].write


def test_wellbeing_and_withdrawal_reach_the_right_departments():
    assert evidence.departments_for("I feel overwhelmed and want to drop out") == ["registry", "wellbeing"]
    assert evidence.departments_for("I feel stressed and want to talk to a counsellor") == ["wellbeing"]


def test_two_part_question_names_both_departments():
    assert evidence.departments_for("Can I pay my fees in instalments and how do I get my student ID card?") == ["finance", "facilities"]
