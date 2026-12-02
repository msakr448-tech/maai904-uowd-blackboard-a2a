# Active agent catalogue — focused default runtime

32 registered A2A endpoints. A registered endpoint is not necessarily an LLM call; direct FAQ, rule, observer and retrieval agents are intentionally efficient. The technical page lists the actual running registry.

| Agent | Role | Purpose |
|---|---|---|
| `blackboard` | shared service | Shared knowledge space for the UOWD agent society. Validates, versions and audits every contribution and notifies subscribers via Pub/Sub. |
| `gateway_agent` | observation | Entry point: establishes who is asking (visitor / student / staff), language and conversation context. |
| `safety_agent` | observation/assessment | Guards the society: prompt-injection, personal-data redaction, restricted decisions and urgent wellbeing signals. |
| `intent_router_agent` | hypothesis | Proposes competing department hypotheses using knowledge-base retrieval voting and detects workflow intents. |
| `query_rewriter_agent` | observation | When evidence is weak, rewrites the question with university vocabulary and widens the department set. |
| `composer_agent` | solution | Drafts a grounded, cited answer from the department evidence, links and workflow action cards. |
| `verifier_agent` | assessment | Grounding and safety gate: checks citations, audience permissions, review dates and textual support. |
| `escalation_agent` | solution | Decides between answering, auto-raising a ticket or referring to the concerned department. |
| `supervisor_agent` | control | Plans two complementary research tasks; the coordinator executes, joins and validates their findings. |
| `website_knowledge_agent` | knowledge | Searches captured approved public website page excerpts and supplies URL provenance. |
| `risk_review_agent` | assessment | Independently evaluates urgency and human-approval obligations without making decisions. |
| `admissions_department_agent` | knowledge | Admissions & Future Students knowledge source: Entry requirements, how to apply, intakes, required documents, English requirements, open days. |
| `registry_department_agent` | knowledge | Registry & Student Services (FRED) knowledge source: Enrolment, transcripts, letters, appeals and grievances, graduation, academic calendar, withdrawals and deferrals. |
| `finance_department_agent` | knowledge | Finance & Student Fees knowledge source: Tuition fees, instalments, payment methods, refunds, fee holds, receipts. |
| `it_services_department_agent` | knowledge | IT & Technical Support (ITTS) knowledge source: UOWD and UOW accounts, passwords, Wi-Fi, printing, computer labs, email, Moodle, SOLS, software. |
| `transport_department_agent` | knowledge | Transport & Parking knowledge source: University buses (Dubai, Sharjah, Abu Dhabi), free metro shuttle, fees and registration, parking. |
| `library_department_agent` | knowledge | Library knowledge source: Opening hours, catalogue, borrowing and renewals, holds, study spaces, laptops, research help. |
| `careers_department_agent` | knowledge | Careers & Employability knowledge source: Career advising, CV and cover letters, interview skills, internships, careers portal, job fairs. |
| `wellbeing_department_agent` | knowledge | Counselling, Wellbeing & Accessibility knowledge source: Confidential personal counselling, stress and wellbeing workshops, disability and accessibility support. |
| `student_life_department_agent` | knowledge | Student Life, Clubs & Sports knowledge source: Clubs and societies, events, sports facilities, student council, volunteering. |
| `academic_programs_department_agent` | knowledge | Faculties & Degree Programs knowledge source: Bachelor, master and PhD programs, majors, subjects, program structure, credit transfer. |
| `scholarships_department_agent` | knowledge | Scholarships & Financial Aid knowledge source: Merit, sports and targeted scholarships, tuition grants, financial aid and eligibility. |
| `international_department_agent` | knowledge | International Students & Visa knowledge source: Student visa sponsorship, Emirates ID, medical tests, housing guidance, arrival support. |
| `facilities_department_agent` | knowledge | Campus Facilities & Services knowledge source: Lost and found, maintenance, room booking, lockers, prayer rooms, food outlets, campus map, security. |
| `exams_department_agent` | knowledge | Exams, Assessment & Academic Integrity knowledge source: Exam timetables, special consideration, deferred exams, results release, academic integrity module. |
| `health_safety_department_agent` | knowledge | Health, Safety & Clinic knowledge source: Campus clinic and first aid, emergencies, health insurance guidance, safety reporting. |
| `alumni_department_agent` | knowledge | Alumni Relations knowledge source: Alumni benefits, network, events, graduate verification requests. |
| `hr_staff_department_agent` | knowledge | Human Resources & Staff Services knowledge source: Staff onboarding, leave, payroll queries, staff ID cards, staff IT requests, policies. |
| `research_department_agent` | knowledge | Research & Graduate Studies knowledge source: PhD and research degrees, ethics approval, research centres, grants, publications support. |
| `ticket_status_agent` | solution | Answers 'what's happening with my request?' from the department queues. |
| `knowledge_gap_agent` | observer | Records unanswered questions (redacted) for the owning department's weekly review. |
| `monitoring_agent` | observer | Counts every event on the bus for observability (Prometheus /metrics and the monitoring dashboard). |

The Supervisor orchestrates two workers for the complex route; the priority-based Blackboard Controller handles other general enquiries. Identity/vision/recovery/campus-service agents are excluded when `LEGACY_FEATURES=false`.
