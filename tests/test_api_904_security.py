"""API boundary tests: a web user's supplied role never authorises privileged content."""
from starlette.testclient import TestClient
from app.main import app
from app.config import settings
from app.a2a.protocol import data_message, rpc_request


def test_internal_a2a_endpoint_rejects_unsigned_calls():
    from app.a2a import auth
    with TestClient(app) as c:
        payload = rpc_request("message/send", {"message": data_message({"action": "list_problems"})})
        assert c.post('/a2a/blackboard', json=payload).status_code == 401
        assert c.post('/a2a/blackboard', json=payload, headers={'X-A2A-Agent': 'console', 'X-A2A-Token': 'forged'}).status_code == 401
        response = c.post('/a2a/blackboard', json=payload, headers=auth.headers('console'))
        assert response.status_code == 200
        assert response.json()['result']['status']['state'] == 'completed'


def test_console_api_requires_staff_or_admin():
    with TestClient(app) as c:
        assert c.get('/api/console/overview').status_code == 403
        assert c.post('/api/console/problems', json={'kind': 'academic', 'student_id': 'STUDENT-1003'}).status_code == 403
        c.post('/api/auth/login', json={'username': '1122334', 'password': 'Student@12345'})
        assert c.get('/api/console/overview').status_code == 403  # students cannot inspect the society


def test_bb_staff_queue_and_live_queue_are_not_public():
    with TestClient(app) as c:
        assert c.get('/api/blackboard/problems').status_code == 403
        assert c.get('/api/a2a/calls').status_code == 403
        assert c.get('/api/staff/queue').status_code == 403
        assert c.get('/api/live/queue').status_code == 403
        assert c.get('/api/inbox').status_code == 403
        assert c.get('/api/metrics/summary').status_code == 403
        assert c.post('/api/live/presence').status_code == 403


def test_staff_cannot_read_another_department_queue():
    from app.services import tickets
    from app import db
    with TestClient(app) as c:
        target = tickets.create('it_services', 'Synthetic IT case', 'Test only',
                                requester={'full_name': 'Test student', 'email': 'demo@example.com'})
        res = c.post('/api/auth/login', json={'username': 'S10001', 'password': 'Staff@12345'})
        assert res.status_code == 200, res.text
        r = c.get('/api/staff/queue?department=it_services')
        assert r.status_code == 200
        assert all(t['department'] == 'registry' for t in r.json()['tickets'])
        assert c.get('/api/tickets/' + target['id']).status_code == 404
        assert c.post('/api/staff/tickets/' + target['id'], json={'status': 'resolved'}).status_code == 404
