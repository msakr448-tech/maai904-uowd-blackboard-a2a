"""Agent frameworks used inside knowledge sources.

The Blackboard architecture lets each agent be built with whatever framework suits it, because agents only meet at
the A2A boundary. In this project:
  * native Python      most knowledge sources (app/agents/base.py)
  * LangGraph          AcademicStandingAgent's reasoning is a LangGraph state graph (graph.py)
  * CrewAI             AdvisorBriefCrew is a two-agent CrewAI crew (crew.py)
  * Node.js            StudentRecordAgent (agents_node/)
LangGraph and CrewAI are optional dependencies (requirements-frameworks.txt). When they are not installed, the same
agents run on a small built-in equivalent and say so in their output - nothing breaks.
"""
