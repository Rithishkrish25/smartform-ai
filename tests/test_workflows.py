"""End-to-end checks for acceptance workflows A-D (run: python tests/test_workflows.py)."""
import os, sys, tempfile
os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from fastapi.testclient import TestClient
import main
c = TestClient(main.app)

def login(email, pw):
    r = c.post("/api/auth/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}

H = login("faculty@smartform.local", "faculty123")

# Workflow A: manual create -> publish -> public submit -> faculty views response
r = c.post("/api/forms", headers=H, json={"title": "AI Quiz 1", "description": "Unit 1",
    "theme": {"color": "#0f766e"},
    "settings": {"quiz": True, "show_results": "immediate", "collect_name": True,
                 "collect_register": True, "one_response": True, "pass_percent": 40},
    "audience": {"type": "anyone"},
    "sections": [{"title": "Section 1", "questions": [
        {"qtype": "multiple_choice", "title": "What is AI?", "options": ["ML", "Simulation of human intelligence"],
         "correct": ["Simulation of human intelligence"], "required": True, "marks": 2},
        {"qtype": "checkboxes", "title": "Pick AI languages", "options": ["Python", "HTML", "R"],
         "correct": ["Python", "R"], "required": True, "marks": 2},
        {"qtype": "paragraph", "title": "Explain supervised learning.", "options": [], "correct": [], "marks": 5}]}]})
assert r.status_code == 200, r.text
form = r.json(); fid, slug = form["id"], form["slug"]
qids = [q["id"] for q in form["sections"][0]["questions"]]
r = c.post(f"/api/forms/{fid}/status", headers=H, json={"status": "published"}); assert r.status_code == 200, r.text
r = c.get(f"/api/public/forms/{slug}"); assert r.status_code == 200 and "correct" not in str(r.json()["sections"]), "answer key leaked!"
r = c.post(f"/api/public/forms/{slug}/submit", json={"student_name": "Test Student", "register_number": "21CS001",
    "answers": {qids[0]: "Simulation of human intelligence", qids[1]: ["Python", "R"], qids[2]: "Learns from labelled data."}})
assert r.status_code == 200 and r.json()["score"] == 4, r.text
r2 = c.post(f"/api/public/forms/{slug}/submit", json={"student_name": "Test Student", "register_number": "21CS001",
    "answers": {qids[0]: "ML", qids[1]: ["Python"], qids[2]: "x"}})
assert r2.status_code == 400, "duplicate submission not blocked"
r = c.get(f"/api/forms/{fid}/responses", headers=H)
assert r.json()["total"] == 1 and r.json()["average_score"] == 4, r.text
for fmt in ("csv", "xlsx", "pdf"):
    r = c.get(f"/api/forms/{fid}/export?format={fmt}", headers=H); assert r.status_code == 200 and len(r.content) > 50, fmt
print("Workflow A (manual -> publish -> submit -> responses/export): PASS")

# Workflow B: paste import (local parser, zero tokens), answer key only when explicit
text = """1. What is Artificial Intelligence?
A) Machine Learning
B) Human Intelligence
C) Simulation of Human Intelligence
D) Data Science
Answer: C

2. Which language is commonly used in AI? [2 marks]
A) Python
B) Java
C) HTML
D) CSS

3. Explain supervised learning."""
r = c.post("/api/ai/import", headers=H, json={"text": text, "use_ai": False}); d = r.json()
assert len(d["questions"]) == 3 and d["tokens_used"] == 0, d
assert d["questions"][0]["correct"] == ["Simulation of Human Intelligence"]
assert d["questions"][1]["correct"] == [] and d["questions"][1]["marks"] == 2
assert d["questions"][2]["qtype"] == "paragraph"
print("Workflow B (paste import, no guessed answer keys): PASS")

# Workflow C: AI generation without a key must fail honestly, never fake questions
if not main.ai_key():
    r = c.post("/api/ai/generate", headers=H, json={"subject": "AI", "topic": "ML", "count": 20})
    assert r.status_code == 503 and "not configured" in r.json()["detail"], r.text
    print("Workflow C (no API key -> honest error, manual still works): PASS")
else:
    print("Workflow C skipped: real AI key present")

# Workflow D: manual + local import consumed zero AI usage
r = c.get("/api/ai/usage", headers=H); assert r.json()["total_requests"] == 0, r.text
print("Workflow D (zero AI tokens for manual/import): PASS")

# Roles: student cannot create forms; admin overview works
HS = login("student@smartform.local", "student123")
assert c.post("/api/forms", headers=HS, json={"title": "x"}).status_code == 403
HA = login("admin@smartform.local", "admin123")
assert c.get("/api/admin/overview", headers=HA).status_code == 200
assert len(c.get("/api/templates", headers=H).json()) >= 11
print("Roles + templates: PASS")
print("\nALL CHECKS PASSED")

# --- gaps finished: audience, editing, notifications, validation, admin lock ---
r = c.post("/api/forms", headers=H, json={"title": "CSE-A only", "settings": {"allow_edit": True, "collect_name": True},
    "audience": {"type": "class", "classes": ["CSE-A"]},
    "sections": [{"title": "S", "questions": [
        {"qtype": "short_answer", "title": "Mobile number", "required": True,
         "validation": {"pattern": "[0-9]{10}"}}]}]})
f2 = r.json(); q2 = f2["sections"][0]["questions"][0]["id"]
c.post(f"/api/forms/{f2['id']}/status", headers=H, json={"status": "published"})
bad = c.post(f"/api/public/forms/{f2['slug']}/submit", json={"student_name": "X", "class_name": "ECE-B", "answers": {q2: "9876543210"}})
assert bad.status_code == 403, bad.text  # audience enforced
bad2 = c.post(f"/api/public/forms/{f2['slug']}/submit", json={"student_name": "X", "class_name": "CSE-A", "answers": {q2: "123"}})
assert bad2.status_code == 400, bad2.text  # validation enforced
ok = c.post(f"/api/public/forms/{f2['slug']}/submit", json={"student_name": "X", "class_name": "CSE-A", "answers": {q2: "9876543210"}})
assert ok.status_code == 200 and ok.json()["edit_token"], ok.text
rid, tok = ok.json()["response_id"], ok.json()["edit_token"]
ed = c.put(f"/api/public/responses/{rid}?token={tok}", json={"student_name": "X", "class_name": "CSE-A", "answers": {q2: "9999999999"}})
assert ed.status_code == 200, ed.text
assert c.put(f"/api/public/responses/{rid}?token=wrong", json={"answers": {q2: "1"}}).status_code == 403
notes = c.get("/api/notifications", headers=H).json()
assert notes["unread"] >= 1 and any("CSE-A only" in n["message"] for n in notes["items"]), notes
assert c.post("/api/auth/register", json={"name": "Evil", "email": "evil@x.com", "password": "secret1", "role": "admin"}).status_code == 403
print("Audience + validation + response editing + notifications + admin lock: PASS")

# --- AI provider path with a mocked Gemini response (no real tokens spent) ---
import json as _json
os.environ["GEMINI_API_KEY"] = "test-key"
calls = {"n": 0}
class FakeResp:
    def raise_for_status(self): pass
    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": _json.dumps({"questions": [
            {"title": "What is ML?", "qtype": "multiple_choice",
             "options": ["A", "B", "C", "D"], "correct": ["A"], "marks": 1, "difficulty": "Medium"}]})}]}}],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 80}}
def fake_post(*a, **k):
    calls["n"] += 1
    assert k["json"]["generationConfig"]["maxOutputTokens"] <= 4000  # output cap enforced
    return FakeResp()
main.httpx.post = fake_post
g1 = c.post("/api/ai/generate", headers=H, json={"subject": "AI", "topic": "ML", "count": 5})
assert g1.status_code == 200 and g1.json()["questions"][0]["title"] == "What is ML?", g1.text
g2 = c.post("/api/ai/generate", headers=H, json={"subject": "AI", "topic": "ML", "count": 5})
assert g2.json()["cached"] is True and calls["n"] == 1, "identical request must hit cache, 0 extra tokens"
usage = c.get("/api/ai/usage", headers=H).json()
assert usage["input_tokens"] == 120 and usage["cached_requests"] >= 1 and usage["tokens_remaining"] < usage["monthly_token_limit"]
print("AI generate (mocked) + cache + token caps + usage: PASS")
print("\nALL EXTENDED CHECKS PASSED")
