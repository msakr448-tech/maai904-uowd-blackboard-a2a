# Blackboard operations

The Blackboard is an independent A2A server (`app/blackboard/agent.py`). Every operation is an A2A `message/send` whose
single **DataPart** carries an `action` plus its parameters - exactly the "application-defined operations exposed
through A2A messages and structured data" recommended in section 3 of the brief. Requests are validated against a
strict pydantic schema (`app/blackboard/schemas.py`; unknown fields are rejected) and the JSON Schema of every
operation is published in the Blackboard's Agent Card under `x-blackboard.operations`.

* **Transport.** In-process the JSON-RPC request is dispatched without a network hop; over HTTP it is
  `POST <blackboard>/a2a/blackboard` with the headers `X-A2A-Agent: <name>` and `X-A2A-Token: <credential>`.
  Requests without a valid credential get HTTP 401.
* **Provenance.** The Blackboard records the *authenticated* caller as `source_agent`. A `source_agent` field in the
  payload is optional; if present it must equal the caller, otherwise the request is refused (`ACCESS_DENIED`).
* **Responses.** The A2A task's result artifact is an envelope `{"ok", "operation", "problem_id", "timestamp",
  "caller", ...}`. Expected failures return a task in state `failed` with `{"ok": false, "error": {"code", "message",
  "details"}}`. Error codes: `VALIDATION_ERROR`, `ACCESS_DENIED`, `VERSION_CONFLICT`, `NOT_FOUND`, `PROBLEM_CLOSED`,
  `DUPLICATE`, `CONFLICT_CLOSED`, `UNKNOWN_OPERATION`.
* **Knowledge types.** `observation`, `hypothesis`, `knowledge`, `analysis`, `solution`, `request`, `control`
  (aliases accepted: `assessment`/`finding` -> analysis, `recommendation` -> solution).

## Operation reference

| Operation | Purpose | Required fields | Who may call it |
|---|---|---|---|
| `read_blackboard` | Retrieve the current shared knowledge (filters: type, topic, author, epoch) | `problem_id` | agents authorised for the problem domain |
| `write_blackboard` | Add a new observation, hypothesis, knowledge item, analysis, solution or request | `problem_id`, `knowledge_type`, `data` | agents authorised for the problem domain |
| `update_knowledge` | Create a new version of an entry, or accept/reject/retract it (optimistic locking) | `entry_id`, `expected_version` | author (new version), arbiter (accept/reject), author (retract) |
| `get_hypotheses` | Retrieve proposed hypotheses, grouped by competing claims | `problem_id` | agents authorised for the problem domain |
| `get_solutions` | Retrieve proposed solutions and the final solution | `problem_id` | agents authorised for the problem domain |
| `get_problem_status` | Check the current problem-solving status | `problem_id` | agents authorised for the problem domain |
| `create_problem` | Open a new problem on the Blackboard | - | principals with create rights (gateways, console) |
| `list_problems` | List problems visible to the caller | - | any authorised principal (filtered by domain) |
| `get_history` | Full version history of one contribution | `entry_id` | agents authorised for the problem domain |
| `get_conflicts` | Competing contributions and how they were resolved | `problem_id` | agents authorised for the problem domain |
| `resolve_conflict` | Arbiter decision on a conflict (accept one, escalate, dismiss) | `problem_id`, `conflict_id`, `decision`, `rationale` | arbiters (verifier, controller, human reviewer) |
| `set_problem_status` | Controller: change the problem lifecycle status | `problem_id`, `status` | controller / admin principals |
| `claim_activation` | Mutual exclusion: claim a unit of work so it runs once | `problem_id`, `key` | any agent of the domain |
| `get_snapshot` | Everything about a problem (entries incl. history, conflicts, audit) | `problem_id` | any agent of the domain (audit only for admins) |

The first six rows are the operations named in the brief. `update_knowledge` **requires** `expected_version`
(optimistic locking) and either creates a new version (`data` / `confidence`, author only) or records a decision
(`status` = accepted / rejected / retracted, or fulfilled / cancelled for requests) with a mandatory `rationale` for
accept/reject.

## Worked examples (captured from a real run)

The examples below were produced by `tests`-style calls against the Blackboard server and copied verbatim
(timestamps and ids will differ on your machine). Long entry lists are trimmed to their key fields.

### The complete A2A envelope (first example)

```json
{
  "jsonrpc": "2.0",
  "id": "rpc-1",
  "method": "message/send",
  "params": {
    "message": {
      "kind": "message",
      "messageId": "msg-112f70e4f65d",
      "role": "user",
      "parts": [
        {
          "kind": "data",
          "data": {
            "action": "create_problem",
            "problem_id": "PATIENT-1001",
            "kind": "cardio",
            "title": "Cardiovascular risk"
          }
        }
      ],
      "contextId": "PATIENT-1001",
      "metadata": {
        "sender": "console",
        "auth": "<HMAC credential of console>"
      }
    },
    "configuration": {
      "blocking": true
    }
  }
}
```

Result artifact of that task:

```json
{
  "ok": true,
  "operation": "create_problem",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.469Z",
  "caller": "console",
  "problem": {
    "problem_id": "PATIENT-1001",
    "kind": "cardio",
    "status": "open",
    "owner_user_id": null,
    "audience": "visitor",
    "session_id": null,
    "cycles": 0,
    "summary": "",
    "title": "Cardiovascular risk",
    "epoch": 0,
    "created_by": "console",
    "metadata": {},
    "completion": null,
    "version": 1,
    "created_iso": "2026-12-01T14:30:49.450Z",
    "updated_iso": "2026-12-01T14:30:49.450Z"
  }
}
```

### 2. write_blackboard (the brief's example, verbatim)

Caller (authenticated): `MonitoringAgent` - task state: **completed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "observation",
  "source_agent": "MonitoringAgent",
  "data": {
    "heart_rate": 145,
    "blood_pressure": "150/95",
    "ecg_status": "abnormal"
  }
}
```

Result:

```json
{
  "ok": true,
  "operation": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.471Z",
  "caller": "MonitoringAgent",
  "entry": {
    "entry_id": "E-3ed3ea9f9cce",
    "lineage_id": "E-3ed3ea9f9cce",
    "knowledge_type": "observation",
    "topic": "observation",
    "source_agent": "MonitoringAgent",
    "data": {
      "heart_rate": 145,
      "blood_pressure": "150/95",
      "ecg_status": "abnormal"
    },
    "status": "active",
    "version": 1,
    "epoch": 0,
    "context": {
      "a2a_task_id": "task-98ef40d4fa63",
      "a2a_message_id": "msg-c8359c185405",
      "transport": "inproc",
      "caller": "MonitoringAgent"
    },
    "created_iso": "2026-12-01T14:30:49.470Z"
  },
  "entry_id": "E-3ed3ea9f9cce",
  "version": 1,
  "duplicate": false
}
```

### 3. read_blackboard (the brief's example, verbatim)

Caller (authenticated): `DiagnosisAgent` - task state: **completed**

DataPart:

```json
{
  "action": "read_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "observation"
}
```

Result:

```json
{
  "ok": true,
  "operation": "read_blackboard",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.472Z",
  "caller": "DiagnosisAgent",
  "entries": [
    {
      "entry_id": "E-3ed3ea9f9cce",
      "lineage_id": "E-3ed3ea9f9cce",
      "knowledge_type": "observation",
      "topic": "observation",
      "source_agent": "MonitoringAgent",
      "data": {
        "heart_rate": 145,
        "blood_pressure": "150/95",
        "ecg_status": "abnormal"
      },
      "status": "active",
      "version": 1,
      "epoch": 0,
      "context": {
        "a2a_task_id": "task-98ef40d4fa63",
        "a2a_message_id": "msg-c8359c185405",
        "transport": "inproc",
        "caller": "MonitoringAgent"
      },
      "created_iso": "2026-12-01T14:30:49.470Z"
    }
  ],
  "count": 1,
  "withheld": 0
}
```

### 4. write_blackboard - a hypothesis that asserts a claim

Caller (authenticated): `RiskAssessmentAgent` - task state: **completed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "hypothesis",
  "topic": "risk_hypothesis",
  "confidence": 0.6,
  "derived_from": [
    "E-3ed3ea9f9cce"
  ],
  "data": {
    "summary": "Possible cardiovascular abnormality",
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "raised"
    }
  }
}
```

Result:

```json
{
  "ok": true,
  "operation": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.474Z",
  "caller": "RiskAssessmentAgent",
  "entry": {
    "entry_id": "E-6b10ec4deead",
    "lineage_id": "E-6b10ec4deead",
    "knowledge_type": "hypothesis",
    "topic": "risk_hypothesis",
    "source_agent": "RiskAssessmentAgent",
    "data": {
      "summary": "Possible cardiovascular abnormality",
      "claim": {
        "key": "cardio.cardiovascular_risk",
        "value": "raised"
      }
    },
    "confidence": 0.6,
    "status": "active",
    "version": 1,
    "derived_from": [
      "E-3ed3ea9f9cce"
    ],
    "epoch": 0,
    "context": {
      "a2a_task_id": "task-9e0eb5e4b5d1",
      "a2a_message_id": "msg-4623d6591e0e",
      "transport": "inproc",
      "caller": "RiskAssessmentAgent"
    },
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "raised"
    },
    "created_iso": "2026-12-01T14:30:49.472Z"
  },
  "entry_id": "E-6b10ec4deead",
  "version": 1,
  "duplicate": false
}
```

### 5. write_blackboard - a competing hypothesis

A different value for the same claim key opens a conflict automatically; both entries stay live.

Caller (authenticated): `DiagnosisAgent` - task state: **completed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "hypothesis",
  "topic": "diagnostic_hypothesis",
  "confidence": 0.5,
  "data": {
    "summary": "Exertional tachycardia is plausible",
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "not raised"
    }
  }
}
```

Result:

```json
{
  "ok": true,
  "operation": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.480Z",
  "caller": "DiagnosisAgent",
  "entry": {
    "entry_id": "E-b737c540851c",
    "lineage_id": "E-b737c540851c",
    "knowledge_type": "hypothesis",
    "topic": "diagnostic_hypothesis",
    "source_agent": "DiagnosisAgent",
    "data": {
      "summary": "Exertional tachycardia is plausible",
      "claim": {
        "key": "cardio.cardiovascular_risk",
        "value": "not raised"
      }
    },
    "confidence": 0.5,
    "status": "active",
    "version": 1,
    "epoch": 0,
    "context": {
      "a2a_task_id": "task-a45a7b48b280",
      "a2a_message_id": "msg-9aedd55c9fbc",
      "transport": "inproc",
      "caller": "DiagnosisAgent"
    },
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "not raised"
    },
    "created_iso": "2026-12-01T14:30:49.474Z"
  },
  "entry_id": "E-b737c540851c",
  "version": 1,
  "duplicate": false
}
```

### 6. get_hypotheses

Caller (authenticated): `DiagnosisAgent` - task state: **completed**

DataPart:

```json
{
  "action": "get_hypotheses",
  "problem_id": "PATIENT-1001"
}
```

Result:

```json
{
  "ok": true,
  "operation": "get_hypotheses",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.480Z",
  "caller": "DiagnosisAgent",
  "hypotheses": [
    {
      "entry_id": "E-6b10ec4deead",
      "lineage_id": "E-6b10ec4deead",
      "knowledge_type": "hypothesis",
      "topic": "risk_hypothesis",
      "source_agent": "RiskAssessmentAgent",
      "data": {
        "summary": "Possible cardiovascular abnormality",
        "claim": {
          "key": "cardio.cardiovascular_risk",
          "value": "raised"
        }
      },
      "confidence": 0.6,
      "status": "active",
      "version": 1,
      "derived_from": [
        "E-3ed3ea9f9cce"
      ],
      "epoch": 0,
      "context": {
        "a2a_task_id": "task-9e0eb5e4b5d1",
        "a2a_message_id": "msg-4623d6591e0e",
        "transport": "inproc",
        "caller": "RiskAssessmentAgent"
      },
      "claim": {
        "key": "cardio.cardiovascular_risk",
        "value": "raised"
      },
      "created_iso": "2026-12-01T14:30:49.472Z"
    },
    {
      "entry_id": "E-b737c540851c",
      "lineage_id": "E-b737c540851c",
      "knowledge_type": "hypothesis",
      "topic": "diagnostic_hypothesis",
      "source_agent": "DiagnosisAgent",
      "data": {
        "summary": "Exertional tachycardia is plausible",
        "claim": {
          "key": "cardio.cardiovascular_risk",
          "value": "not raised"
        }
      },
      "confidence": 0.5,
      "status": "active",
      "version": 1,
      "epoch": 0,
      "context": {
        "a2a_task_id": "task-a45a7b48b280",
        "a2a_message_id": "msg-9aedd55c9fbc",
        "transport": "inproc",
        "caller": "DiagnosisAgent"
      },
      "claim": {
        "key": "cardio.cardiovascular_risk",
        "value": "not raised"
      },
      "created_iso": "2026-12-01T14:30:49.474Z"
    }
  ],
  "count": 2,
  "competing": [
    {
      "claim_key": "cardio.cardiovascular_risk",
      "proposals": [
        {
          "entry_id": "E-6b10ec4deead",
          "agent": "RiskAssessmentAgent",
          "value": "raised",
          "status": "active",
          "confidence": 0.6,
          "version": 1
        },
        {
          "entry_id": "E-b737c540851c",
          "agent": "DiagnosisAgent",
          "value": "not raised",
          "status": "active",
          "confidence": 0.5,
          "version": 1
        }
      ]
    }
  ]
}
```

### 7. update_knowledge - new version with optimistic locking

Caller (authenticated): `RiskAssessmentAgent` - task state: **completed**

DataPart:

```json
{
  "action": "update_knowledge",
  "entry_id": "E-6b10ec4deead",
  "expected_version": 1,
  "confidence": 0.8,
  "data": {
    "summary": "Possible cardiovascular abnormality",
    "confirmed_on_repeat": true,
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "raised"
    }
  }
}
```

Result:

```json
{
  "ok": true,
  "operation": "update_knowledge",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.483Z",
  "caller": "RiskAssessmentAgent",
  "entry": {
    "entry_id": "E-91e0f03e3f36",
    "lineage_id": "E-6b10ec4deead",
    "knowledge_type": "hypothesis",
    "topic": "risk_hypothesis",
    "source_agent": "RiskAssessmentAgent",
    "data": {
      "summary": "Possible cardiovascular abnormality",
      "confirmed_on_repeat": true,
      "claim": {
        "key": "cardio.cardiovascular_risk",
        "value": "raised"
      }
    },
    "confidence": 0.8,
    "status": "active",
    "version": 2,
    "parent_id": "E-6b10ec4deead",
    "derived_from": [
      "E-3ed3ea9f9cce"
    ],
    "epoch": 0,
    "context": {
      "a2a_task_id": "task-2178c018492e",
      "a2a_message_id": "msg-256f95d8ea8f",
      "transport": "inproc",
      "caller": "RiskAssessmentAgent"
    },
    "claim": {
      "key": "cardio.cardiovascular_risk",
      "value": "raised"
    },
    "created_iso": "2026-12-01T14:30:49.481Z"
  },
  "entry_id": "E-91e0f03e3f36",
  "version": 2
}
```

### 8. update_knowledge - stale expected_version

The caller read version 1 but the head is version 2: the write is refused, nothing is overwritten.

Caller (authenticated): `RiskAssessmentAgent` - task state: **failed**

DataPart:

```json
{
  "action": "update_knowledge",
  "entry_id": "E-6b10ec4deead",
  "expected_version": 1,
  "data": {
    "summary": "stale write"
  }
}
```

Result:

```json
{
  "ok": false,
  "error": {
    "code": "VERSION_CONFLICT",
    "message": "E-6b10ec4deead is at v2, you expected v1",
    "details": {
      "current_version": 2,
      "head_entry_id": "E-91e0f03e3f36",
      "lineage_id": "E-6b10ec4deead"
    }
  }
}
```

### 9. write_blackboard - a proposed solution

Caller (authenticated): `RecommendationAgent` - task state: **completed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "solution",
  "topic": "recommendation",
  "data": {
    "headline": "Escalate to healthcare professional",
    "actions": [
      "Escalate to healthcare professional",
      "Review patient measurements and symptoms"
    ]
  }
}
```

Result:

```json
{
  "ok": true,
  "operation": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.485Z",
  "caller": "RecommendationAgent",
  "entry": {
    "entry_id": "E-f16d98091982",
    "lineage_id": "E-f16d98091982",
    "knowledge_type": "solution",
    "topic": "recommendation",
    "source_agent": "RecommendationAgent",
    "data": {
      "headline": "Escalate to healthcare professional",
      "actions": [
        "Escalate to healthcare professional",
        "Review patient measurements and symptoms"
      ]
    },
    "status": "active",
    "version": 1,
    "epoch": 0,
    "context": {
      "a2a_task_id": "task-610fb0548dea",
      "a2a_message_id": "msg-5ef26c0fa085",
      "transport": "inproc",
      "caller": "RecommendationAgent"
    },
    "created_iso": "2026-12-01T14:30:49.483Z"
  },
  "entry_id": "E-f16d98091982",
  "version": 1,
  "duplicate": false
}
```

### 10. get_solutions

Caller (authenticated): `DiagnosisAgent` - task state: **completed**

DataPart:

```json
{
  "action": "get_solutions",
  "problem_id": "PATIENT-1001"
}
```

Result:

```json
{
  "ok": true,
  "operation": "get_solutions",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.485Z",
  "caller": "DiagnosisAgent",
  "solutions": [
    {
      "entry_id": "E-f16d98091982",
      "lineage_id": "E-f16d98091982",
      "knowledge_type": "solution",
      "topic": "recommendation",
      "source_agent": "RecommendationAgent",
      "data": {
        "headline": "Escalate to healthcare professional",
        "actions": [
          "Escalate to healthcare professional",
          "Review patient measurements and symptoms"
        ]
      },
      "status": "active",
      "version": 1,
      "epoch": 0,
      "context": {
        "a2a_task_id": "task-610fb0548dea",
        "a2a_message_id": "msg-5ef26c0fa085",
        "transport": "inproc",
        "caller": "RecommendationAgent"
      },
      "created_iso": "2026-12-01T14:30:49.483Z"
    }
  ],
  "count": 1,
  "final": null
}
```

### 11. get_problem_status

Caller (authenticated): `controller` - task state: **completed**

DataPart:

```json
{
  "action": "get_problem_status",
  "problem_id": "PATIENT-1001"
}
```

Result:

```json
{
  "ok": true,
  "operation": "get_problem_status",
  "problem_id": "PATIENT-1001",
  "timestamp": "2026-12-01T14:30:49.486Z",
  "caller": "controller",
  "kind": "cardio",
  "title": "Cardiovascular risk",
  "status": "open",
  "epoch": 0,
  "cycles": 0,
  "audience": "visitor",
  "counts": {
    "hypothesis": 2,
    "observation": 1,
    "solution": 1
  },
  "topics": [
    "diagnostic_hypothesis",
    "observation",
    "recommendation",
    "risk_hypothesis"
  ],
  "entry_count": 4,
  "revisions": 1,
  "open_requests": [],
  "open_conflicts": 1,
  "contributors": [
    "DiagnosisAgent",
    "MonitoringAgent",
    "RecommendationAgent",
    "RiskAssessmentAgent"
  ],
  "completion": null,
  "updated_iso": "2026-12-01T14:30:49.483Z"
}
```

### 12. Rejected - impersonation

source_agent must equal the authenticated caller.

Caller (authenticated): `DiagnosisAgent` - task state: **failed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "observation",
  "source_agent": "MonitoringAgent",
  "data": {
    "heart_rate": 60
  }
}
```

Result:

```json
{
  "ok": false,
  "error": {
    "code": "ACCESS_DENIED",
    "message": "source_agent 'MonitoringAgent' does not match the authenticated caller 'DiagnosisAgent' - provenance cannot be self-declared",
    "details": null
  }
}
```

### 13. Rejected - outside the agent's write rights

Caller (authenticated): `MonitoringAgent` - task state: **failed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "solution",
  "data": {
    "x": 1
  }
}
```

Result:

```json
{
  "ok": false,
  "error": {
    "code": "ACCESS_DENIED",
    "message": "MonitoringAgent may not write 'solution' entries",
    "details": {
      "allowed": [
        "observation"
      ]
    }
  }
}
```

### 14. Rejected - schema validation

Caller (authenticated): `MonitoringAgent` - task state: **failed**

DataPart:

```json
{
  "action": "write_blackboard",
  "problem_id": "PATIENT-1001",
  "knowledge_type": "observation",
  "data": {
    "x": 1
  },
  "priority": "high"
}
```

Result:

```json
{
  "ok": false,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "invalid 'write_blackboard' request",
    "details": [
      {
        "field": "priority",
        "error": "Extra inputs are not permitted"
      }
    ]
  }
}
```

## Using the operations yourself

* **Console:** `/console.html#/operations` sends any payload as `console`, `human_reviewer` or anonymously and shows the
  raw JSON-RPC request and response.
* **External client:** `python scripts/a2a_client_demo.py [--base http://127.0.0.1:8001]` performs the brief's exact
  interaction over HTTP with its own credentials, plus three refused requests.
* **Any language:** `agents_node/patient_history_agent.mjs` is a Node.js agent that uses these same operations.
* **REST client:** `requests.http` contains ready-made requests for VS Code's REST Client extension.
