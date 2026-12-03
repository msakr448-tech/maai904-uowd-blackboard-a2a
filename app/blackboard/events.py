"""Backward-compatible alias: `BUS` is the process's Publish/Subscribe broker (see app/pubsub).

Topic catalogue
  Blackboard change notifications (published BY the Blackboard server after a committed change):
    bb.problem.created  bb.problem.status  bb.entry.created  bb.entry.versioned  bb.entry.status
    bb.request.opened   bb.request.fulfilled  bb.conflict.opened  bb.conflict.resolved
  A2A task lifecycle (published by the A2A server that executes the task):
    a2a.task.submitted  a2a.task.working  a2a.task.completed  a2a.task.failed  a2a.task.canceled
  Controller:  controller.started  controller.cycle  controller.completed
  Domain events (published by agents):
    safety.alert.urgent  academic.engagement.alert  gap.detected  gap.logged
  Application: ticket.*  live.*  review.*  kb.*  mail.sent
"""
from ..pubsub import PUBSUB as BUS  # noqa: F401
