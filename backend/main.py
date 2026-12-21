"""SmartForm AI - independent Google Forms-like platform for colleges.
Manual form building works with zero AI calls. AI import parsing is local-first
(zero tokens); AI generation / AI refinement use a configurable Gemini/OpenAI
provider only when an API key is configured, with caching, quotas and usage logs.
"""
import csv, hashlib, hmac, io, json, os, re, secrets, smtplib, time, uuid
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer,
                        String, Text, create_engine, func)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker, selectinload
from sqlalchemy.pool import NullPool

BASE = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("DATABASE_URL") or ("sqlite:////tmp/smartform.db" if os.getenv("VERCEL") else f"sqlite:///{BASE/'smartform.db'}")
SECRET = os.getenv("SECRET_KEY", "dev-secret-change-in-production")
AI_PROVIDER = os.getenv("AI_PROVIDER", "gemini").lower()          # gemini | openai
AI_MODEL = os.getenv("AI_MODEL", "gemini-2.0-flash" if AI_PROVIDER == "gemini" else "gpt-4o-mini")
AI_MAX_INPUT_CHARS = int(os.getenv("AI_MAX_INPUT_CHARS", "30000"))  # ~7.5k tokens max input
AI_MAX_OUTPUT_TOKENS = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "4000"))
AI_PER_MINUTE_LIMIT = int(os.getenv("AI_PER_MINUTE_LIMIT", "3"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
UPLOAD_DIR = Path("/tmp/uploads") if os.getenv("VERCEL") else BASE / "uploads"

if DATABASE_URL.startswith("postgres"):  # Neon/Vercel Postgres via psycopg v3
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1)
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_size=5, max_overflow=5, pool_recycle=300,
                           pool_pre_ping=True, connect_args={"connect_timeout": 10})
Session = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()
now = lambda: datetime.now(timezone.utc)

class Institution(Base):
    __tablename__ = "institutions"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    name = Column(String, nullable=False); logo_url = Column(String, default="")
    created_at = Column(DateTime, default=now)
class Department(Base):
    __tablename__ = "departments"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, ForeignKey("institutions.id"), index=True)
    name = Column(String, nullable=False)
class User(Base):
    __tablename__ = "users"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, ForeignKey("institutions.id"), index=True)
    department_id = Column(String, ForeignKey("departments.id"), nullable=True)
    name = Column(String, nullable=False); email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False); role = Column(String, default="faculty")  # admin|faculty|student
    register_number = Column(String, default=""); class_name = Column(String, default="")
    ai_daily_limit = Column(Integer, default=20); created_at = Column(DateTime, default=now)
class ClassRoom(Base):
    __tablename__ = "classes"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, ForeignKey("institutions.id"), index=True)
    department_id = Column(String, ForeignKey("departments.id"), nullable=True)
    name = Column(String); batch = Column(String, default=""); academic_year = Column(String, default="")
class Subject(Base):
    __tablename__ = "subjects"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, ForeignKey("institutions.id"), index=True)
    department_id = Column(String, ForeignKey("departments.id"), nullable=True)
    name = Column(String); code = Column(String, default="")
class Form(Base):
    __tablename__ = "forms"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, ForeignKey("institutions.id"), index=True)
    owner_id = Column(String, ForeignKey("users.id"), index=True)
    title = Column(String, default="Untitled form"); description = Column(Text, default="")
    slug = Column(String, unique=True, index=True)
    status = Column(String, default="draft")  # draft|published|closed
    theme = Column(Text, default='{"color":"#0f766e","cover":""}')
    settings = Column(Text, default="{}")     # dates, limits, collect_*, quiz, shuffle, confirmation...
    audience = Column(Text, default='{"type":"anyone","classes":[],"departments":[]}')
    results_released = Column(Boolean, default=False)
    created_at = Column(DateTime, default=now); updated_at = Column(DateTime, default=now, onupdate=now)
    sections = relationship("Section", back_populates="form", cascade="all,delete-orphan", order_by="Section.position")
    responses = relationship("FormResponse", back_populates="form", cascade="all,delete-orphan")
class Section(Base):
    __tablename__ = "form_sections"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    form_id = Column(String, ForeignKey("forms.id"), index=True)
    title = Column(String, default="Section"); description = Column(Text, default="")
    position = Column(Integer, default=0)
    form = relationship("Form", back_populates="sections")
    questions = relationship("Question", back_populates="section", cascade="all,delete-orphan", order_by="Question.position")
class Question(Base):
    __tablename__ = "questions"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    section_id = Column(String, ForeignKey("form_sections.id"), index=True)
    form_id = Column(String, ForeignKey("forms.id"), index=True)
    qtype = Column(String, default="multiple_choice")
    title = Column(Text, default="Question"); description = Column(Text, default="")
    required = Column(Boolean, default=False); position = Column(Integer, default=0)
    options = Column(Text, default="[]")       # JSON list of strings (rows for grids)
    columns = Column(Text, default="[]")       # JSON list (grid columns)
    correct = Column(Text, default="[]")       # JSON list of correct option texts
    marks = Column(Float, default=1); negative_marks = Column(Float, default=0)
    image_url = Column(String, default=""); validation = Column(Text, default="{}")
    subject = Column(String, default=""); topic = Column(String, default=""); difficulty = Column(String, default="")
    section = relationship("Section", back_populates="questions")
class FormResponse(Base):
    __tablename__ = "responses"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    form_id = Column(String, ForeignKey("forms.id"), index=True)
    student_name = Column(String, default=""); student_email = Column(String, default="")
    register_number = Column(String, default=""); class_name = Column(String, default="")
    department = Column(String, default=""); edit_token = Column(String, default="")
    score = Column(Float, nullable=True); total_marks = Column(Float, nullable=True)
    tab_switches = Column(Integer, default=0)
    submitted_at = Column(DateTime, default=now)
    form = relationship("Form", back_populates="responses")
    answers = relationship("Answer", back_populates="response", cascade="all,delete-orphan")
class Answer(Base):
    __tablename__ = "answers"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    response_id = Column(String, ForeignKey("responses.id"), index=True)
    question_id = Column(String, index=True); value = Column(Text, default="")  # JSON
    is_correct = Column(Boolean, nullable=True); awarded = Column(Float, nullable=True)
    response = relationship("FormResponse", back_populates="answers")
class Template(Base):
    __tablename__ = "form_templates"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, nullable=True); owner_id = Column(String, nullable=True)
    name = Column(String); category = Column(String, default="General"); data = Column(Text, default="{}")
class BankQuestion(Base):
    __tablename__ = "question_bank"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, index=True); owner_id = Column(String, index=True)
    subject = Column(String, default=""); unit = Column(String, default=""); topic = Column(String, default="")
    difficulty = Column(String, default=""); tags = Column(String, default=""); data = Column(Text, default="{}")
class AIUsage(Base):
    __tablename__ = "ai_usage_logs"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, index=True); user_id = Column(String, index=True)
    feature = Column(String); provider = Column(String); model = Column(String)
    input_tokens = Column(Integer, default=0); output_tokens = Column(Integer, default=0)
    estimated_cost_usd = Column(Float, default=0); cached = Column(Boolean, default=False)
    created_at = Column(DateTime, default=now)
class AICache(Base):
    __tablename__ = "ai_cache"
    key = Column(String, primary_key=True); result = Column(Text); created_at = Column(DateTime, default=now)
class AIConfig(Base):
    __tablename__ = "ai_provider_config"
    institution_id = Column(String, primary_key=True)
    daily_request_limit = Column(Integer, default=200); monthly_token_limit = Column(Integer, default=500000)
    max_questions_per_generation = Column(Integer, default=30)
class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, index=True); user_id = Column(String)
    action = Column(String); detail = Column(Text, default=""); created_at = Column(DateTime, default=now)
class Notification(Base):
    __tablename__ = "notifications"
    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    institution_id = Column(String, index=True); user_id = Column(String, index=True)
    message = Column(Text); is_read = Column(Boolean, default=False); created_at = Column(DateTime, default=now)

Base.metadata.create_all(engine)
try:
    from sqlalchemy import text as _t
    with engine.begin() as _c: _c.execute(_t("ALTER TABLE responses ADD COLUMN tab_switches INTEGER DEFAULT 0"))
except Exception: pass
from fastapi.middleware.gzip import GZipMiddleware
app = FastAPI(title="SmartForm AI", version="1.0.0")
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

def db():
    s = Session()
    try: yield s
    finally: s.close()
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120_000).hex()
def check_pw(pw, stored):
    try: return hmac.compare_digest(hash_pw(pw, stored.split("$")[0]), stored)
    except Exception: return False
def make_token(user):
    payload = f"{user.id}.{int(time.time())+7*86400}"
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig
def current_user(authorization: str = Header(default=""), s=Depends(db)):
    if not authorization.startswith("Bearer "): raise HTTPException(401, "Login required")
    parts = authorization[7:].split(".")
    if len(parts) != 3: raise HTTPException(401, "Invalid token")
    uid, exp, sig = parts
    if int(exp) < time.time() or not hmac.compare_digest(
            hmac.new(SECRET.encode(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest(), sig):
        raise HTTPException(401, "Session expired, login again")
    u = s.get(User, uid)
    if not u: raise HTTPException(401, "Session expired — please login again")
    return u
def require(user, roles):
    if user.role not in roles: raise HTTPException(403, f"Only {'/'.join(roles)} can do this")
def audit(s, user, action, detail=""):
    s.add(AuditLog(institution_id=user.institution_id, user_id=user.id, action=action, detail=detail))
def notify(s, institution_id, user_id, message):
    if user_id: s.add(Notification(institution_id=institution_id, user_id=user_id, message=message))
def send_email(to, subject, body):
    """Best-effort SMTP email; silently skipped unless SMTP_* env is configured."""
    host = os.getenv("SMTP_HOST")
    if not host or not to: return False
    try:
        msg = EmailMessage(); msg["From"] = os.getenv("SMTP_FROM", "smartform@localhost")
        msg["To"] = to; msg["Subject"] = subject; msg.set_content(body)
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10) as srv:
            if os.getenv("SMTP_TLS", "1") == "1": srv.starttls()
            if os.getenv("SMTP_USER"): srv.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
            srv.send_message(msg)
        return True
    except Exception:
        return False
def slugify(title):
    base = re.sub(r"[^a-z0-9]+", "-", (title or "form").lower()).strip("-")[:40] or "form"
    return f"{base}-{secrets.token_hex(3)}"
def jload(v, default):
    try: return json.loads(v) if v else default
    except Exception: return default

TEMPLATES = [
 ("MCQ Quiz","Quiz",[("multiple_choice","Sample question?",["Option A","Option B","Option C","Option D"])]),
 ("Internal Assessment","Assessment",[("multiple_choice","Question 1",["A","B","C","D"]),("paragraph","Explain in detail.",[])]),
 ("Assignment Submission","Assignment",[("short_answer","Assignment title",[]),("file_upload","Upload your assignment",[])]),
 ("Student Feedback","Feedback",[("rating","Overall rating",[]),("paragraph","Your suggestions",[])]),
 ("Faculty Feedback","Feedback",[("linear_scale","Teaching clarity",[]),("paragraph","Comments",[])]),
 ("Course Evaluation","Feedback",[("multiple_choice","Course difficulty",["Easy","Medium","Hard"]),("paragraph","What should improve?",[])]),
 ("Event Registration","Registration",[("short_answer","Full name",[]),("short_answer","Department",[]),("dropdown","Year",["I Year","II Year","III Year","IV Year"])]),
 ("Attendance Form","Attendance",[("short_answer","Register number",[]),("multiple_choice","Present?",["Present","Absent"])]),
 ("Placement Assessment","Assessment",[("multiple_choice","Aptitude question",["A","B","C","D"]),("short_answer","Coding answer",[])]),
 ("Survey Form","Survey",[("multiple_choice","Your choice",["Yes","No","Maybe"]),("paragraph","Why?",[])]),
 ("General Questionnaire","General",[("short_answer","Your answer",[])]),
]
def seed():
    s = Session()
    if not s.query(Institution).first():
        inst = Institution(id="demo-institution", name="Demo Institute of Technology"); s.add(inst); s.flush()
        dept = Department(id="demo-department", institution_id=inst.id, name="Computer Science"); s.add(dept); s.flush()
        for uid, name, email, pw, role in [("demo-admin","Admin","admin@smartform.local","admin123","admin"),
                                      ("demo-faculty","Demo Faculty","faculty@smartform.local","faculty123","faculty"),
                                      ("demo-student","Demo Student","student@smartform.local","student123","student")]:
            s.add(User(id=uid, institution_id=inst.id, department_id=dept.id, name=name, email=email,
                       password_hash=hash_pw(pw), role=role))
        s.add(ClassRoom(institution_id=inst.id, department_id=dept.id, name="CSE-A", batch="2023-2027", academic_year="2026-27"))
        s.add(Subject(institution_id=inst.id, department_id=dept.id, name="Artificial Intelligence", code="CS801"))
        s.add(AIConfig(institution_id=inst.id))
        for name, cat, qs in TEMPLATES:
            s.add(Template(institution_id=inst.id, name=name, category=cat, data=json.dumps(
                {"title": name, "description": "", "sections": [{"title": "Section 1", "questions": [
                    {"qtype": t, "title": q, "options": o, "required": True, "marks": 1} for t, q, o in qs]}]})))
        s.commit()
    s.close()
seed()

# ---------- schemas ----------
class AuthIn(BaseModel):
    name: str = ""; email: str; password: str; role: str = "faculty"; institution: str = ""
class QuestionIn(BaseModel):
    id: str | None = None; qtype: str = "multiple_choice"; title: str = "Question"
    description: str = ""; required: bool = False; options: list = []; columns: list = []
    correct: list = []; marks: float = 1; negative_marks: float = 0; image_url: str = ""
    validation: dict = {}; subject: str = ""; topic: str = ""; difficulty: str = ""
class SectionIn(BaseModel):
    id: str | None = None; title: str = "Section"; description: str = ""; questions: list[QuestionIn] = []
class FormIn(BaseModel):
    title: str = "Untitled form"; description: str = ""; theme: dict = {}; settings: dict = {}
    audience: dict = {}; sections: list[SectionIn] = []
class SubmitIn(BaseModel):
    student_name: str = ""; student_email: str = ""; register_number: str = ""
    class_name: str = ""; department: str = ""; answers: dict = {}; access_code: str = ""; tab_switches: int = 0
class ImportIn(BaseModel):
    text: str; use_ai: bool = False
class GenerateIn(BaseModel):
    subject: str = ""; topic: str; unit: str = ""; description: str = ""
    count: int = 10; qtype: str = "multiple_choice"; difficulty: str = "Medium"
    marks: float = 1; language: str = "English"
class NameIn(BaseModel):
    name: str; extra: str = ""; department_id: str | None = None

def user_out(u): return {"id": u.id, "name": u.name, "email": u.email, "role": u.role,
    "institution_id": u.institution_id, "department_id": u.department_id,
    "register_number": u.register_number, "class_name": u.class_name}
def question_out(q, public=False):
    d = {"id": q.id, "qtype": q.qtype, "title": q.title, "description": q.description,
         "required": q.required, "options": jload(q.options, []), "columns": jload(q.columns, []),
         "marks": q.marks, "negative_marks": q.negative_marks, "image_url": q.image_url,
         "validation": jload(q.validation, {}), "subject": q.subject, "topic": q.topic, "difficulty": q.difficulty}
    if not public: d["correct"] = jload(q.correct, [])
    return d
_pub_cache = {}
def form_out(s, f, public=False, with_responses=False):
    d = {"id": f.id, "title": f.title, "description": f.description, "slug": f.slug, "status": f.status,
         "theme": jload(f.theme, {}), "settings": jload(f.settings, {}), "audience": jload(f.audience, {}),
         "results_released": f.results_released, "owner_id": f.owner_id,
         "created_at": str(f.created_at), "updated_at": str(f.updated_at),
         "response_count": 0 if public else s.query(FormResponse).filter_by(form_id=f.id).count(),
         "sections": [{"id": sec.id, "title": sec.title, "description": sec.description,
                       "questions": [question_out(q, public) for q in sec.questions]} for sec in f.sections]}
    return d
def own_form(s, user, fid):
    f = s.get(Form, fid)
    if not f or f.institution_id != user.institution_id: raise HTTPException(404, "Form not found")
    if user.role != "admin" and f.owner_id != user.id: raise HTTPException(403, "Not your form")
    return f
def save_form_body(s, f, body: FormIn):
    f.title, f.description = body.title, body.description
    f.theme, f.settings, f.audience = json.dumps(body.theme), json.dumps(body.settings), json.dumps(body.audience)
    for sec in list(f.sections): s.delete(sec)
    s.flush()
    for i, sec in enumerate(body.sections or [SectionIn()]):
        ns = Section(form_id=f.id, title=sec.title, description=sec.description, position=i); s.add(ns); s.flush()
        for j, q in enumerate(sec.questions):
            s.add(Question(section_id=ns.id, form_id=f.id, qtype=q.qtype, title=q.title,
                description=q.description, required=q.required, position=j,
                options=json.dumps(q.options), columns=json.dumps(q.columns), correct=json.dumps(q.correct),
                marks=q.marks, negative_marks=q.negative_marks, image_url=q.image_url,
                validation=json.dumps(q.validation), subject=q.subject, topic=q.topic, difficulty=q.difficulty))
    f.updated_at = now(); _pub_cache.pop(f.slug, None)

# ---------- auth & institution ----------
@app.post("/api/auth/register")
def register(body: AuthIn, s=Depends(db)):
    if s.query(User).filter_by(email=body.email.lower()).first(): raise HTTPException(400, "Email already registered")
    if body.role not in ("admin", "faculty", "student"): raise HTTPException(400, "Invalid role")
    if body.role == "admin" and s.query(User).count() and os.getenv("ALLOW_ADMIN_REGISTER") != "1":
        raise HTTPException(403, "Admin accounts are created by an existing admin. Register as faculty/student.")
    inst = None
    if body.institution:
        inst = s.query(Institution).filter_by(name=body.institution).first()
        if not inst:
            inst = Institution(name=body.institution); s.add(inst); s.flush(); s.add(AIConfig(institution_id=inst.id))
    else:
        inst = s.query(Institution).first()
    u = User(institution_id=inst.id, name=body.name or body.email.split("@")[0], email=body.email.lower(),
             password_hash=hash_pw(body.password), role=body.role)
    s.add(u); s.commit()
    return {"token": make_token(u), "user": user_out(u)}
@app.post("/api/auth/login")
def login(body: AuthIn, s=Depends(db)):
    u = s.query(User).filter_by(email=body.email.lower()).first()
    if not u or not check_pw(body.password, u.password_hash): raise HTTPException(401, "Wrong email or password")
    return {"token": make_token(u), "user": user_out(u)}
@app.get("/api/me")
def me(user=Depends(current_user)): return user_out(user)

@app.get("/api/org")
def org(user=Depends(current_user), s=Depends(db)):
    iid = user.institution_id
    return {"institution": (lambda i: {"id": i.id, "name": i.name, "logo_url": i.logo_url} if i else None)(s.get(Institution, iid)),
      "departments": [{"id": d.id, "name": d.name} for d in s.query(Department).filter_by(institution_id=iid)],
      "classes": [{"id": c.id, "name": c.name, "batch": c.batch, "academic_year": c.academic_year} for c in s.query(ClassRoom).filter_by(institution_id=iid)],
      "subjects": [{"id": x.id, "name": x.name, "code": x.code} for x in s.query(Subject).filter_by(institution_id=iid)],
      "users": [user_out(u) for u in s.query(User).filter_by(institution_id=iid)] if user.role == "admin" else []}
@app.post("/api/org/{kind}")
def org_add(kind: str, body: NameIn, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    model = {"departments": Department, "classes": ClassRoom, "subjects": Subject}.get(kind)
    if not model: raise HTTPException(404, "Unknown type")
    obj = model(institution_id=user.institution_id, name=body.name)
    if kind == "classes": obj.batch, obj.academic_year = body.extra, ""
    if kind == "subjects": obj.code = body.extra
    if body.department_id and hasattr(obj, "department_id"): obj.department_id = body.department_id
    s.add(obj); audit(s, user, f"create_{kind}", body.name); s.commit()
    return {"id": obj.id, "name": obj.name}
@app.get("/api/admin/overview")
def admin_overview(user=Depends(current_user), s=Depends(db)):
    require(user, ["admin"]); iid = user.institution_id
    return {"users": s.query(User).filter_by(institution_id=iid).count(),
      "faculty": s.query(User).filter_by(institution_id=iid, role="faculty").count(),
      "students": s.query(User).filter_by(institution_id=iid, role="student").count(),
      "forms": s.query(Form).filter_by(institution_id=iid).count(),
      "responses": s.query(FormResponse).join(Form).filter(Form.institution_id == iid).count(),
      "ai_requests": s.query(AIUsage).filter_by(institution_id=iid).count(),
      "audit": [{"action": a.action, "detail": a.detail, "at": str(a.created_at)}
                for a in s.query(AuditLog).filter_by(institution_id=iid).order_by(AuditLog.created_at.desc()).limit(20)]}

# ---------- dashboard ----------
@app.get("/api/dashboard")
def dashboard(user=Depends(current_user), s=Depends(db)):
    if user.role == "student":
        forms = s.query(Form).filter_by(institution_id=user.institution_id, status="published").all()
        mine = {r.form_id: r for r in s.query(FormResponse).filter(
            (FormResponse.student_email == user.email) | (FormResponse.register_number == user.register_number)).all() if user.email}
        return {"role": "student", "assigned": [
            {"id": f.id, "title": f.title, "slug": f.slug, "done": f.id in mine,
             "score": mine[f.id].score if f.id in mine and f.results_released else None,
             "total": mine[f.id].total_marks if f.id in mine else None} for f in forms]}
    q = s.query(Form).filter_by(institution_id=user.institution_id)
    if user.role != "admin": q = q.filter_by(owner_id=user.id)
    forms = q.order_by(Form.updated_at.desc()).all()
    resp = s.query(FormResponse).join(Form).filter(Form.id.in_([f.id for f in forms] or ["-"])).all()
    scores = [r.score / r.total_marks * 100 for r in resp if r.score is not None and r.total_marks]
    usage = s.query(AIUsage).filter_by(user_id=user.id).all()
    return {"role": user.role, "total_forms": len(forms),
      "published": sum(f.status == "published" for f in forms), "drafts": sum(f.status == "draft" for f in forms),
      "total_responses": len(resp), "average_percent": round(sum(scores)/len(scores), 1) if scores else None,
      "ai_requests": len(usage), "ai_tokens": sum(u.input_tokens + u.output_tokens for u in usage),
      "recent": [{"id": f.id, "title": f.title, "slug": f.slug, "status": f.status,
        "response_count": sum(1 for r in resp if r.form_id == f.id), "sections": []} for f in forms[:8]]}

# ---------- forms CRUD ----------
@app.get("/api/forms")
def list_forms(user=Depends(current_user), s=Depends(db)):
    q = s.query(Form).filter_by(institution_id=user.institution_id)
    if user.role == "faculty": q = q.filter_by(owner_id=user.id)
    forms = q.order_by(Form.updated_at.desc()).all()
    counts = dict(s.query(FormResponse.form_id, func.count(FormResponse.id))
                  .filter(FormResponse.form_id.in_([f.id for f in forms] or [""]))
                  .group_by(FormResponse.form_id).all())
    return [{"id": f.id, "title": f.title, "description": f.description, "slug": f.slug,
             "status": f.status, "theme": jload(f.theme, {}), "settings": jload(f.settings, {}),
             "audience": jload(f.audience, {}), "results_released": f.results_released,
             "owner_id": f.owner_id, "created_at": str(f.created_at), "updated_at": str(f.updated_at),
             "response_count": counts.get(f.id, 0), "sections": []} for f in forms]
@app.post("/api/forms")
def create_form(body: FormIn, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    f = Form(institution_id=user.institution_id, owner_id=user.id, slug=slugify(body.title))
    s.add(f); s.flush(); save_form_body(s, f, body); audit(s, user, "create_form", f.title); s.commit()
    return form_out(s, f)
@app.post("/api/forms/publish-new")
def create_and_publish(body: FormIn, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    if not (body.title or "").strip() or body.title.strip().lower() == "untitled form":
        raise HTTPException(400, "Form name is compulsory. Please enter a form name before publishing.")
    f = Form(institution_id=user.institution_id, owner_id=user.id, slug=slugify(body.title), status="published")
    s.add(f); s.flush(); save_form_body(s, f, body); audit(s, user, "form_published", f.title); s.commit()
    return {"id": f.id, "slug": f.slug, "status": f.status, "public_url": f"/forms/{f.slug}"}
@app.get("/api/forms/{fid}")
def get_form(fid: str, user=Depends(current_user), s=Depends(db)):
    return form_out(s, own_form(s, user, fid))
@app.put("/api/forms/{fid}")
def update_form(fid: str, body: FormIn, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); save_form_body(s, f, body); s.commit(); return form_out(s, f)
@app.post("/api/auth/change-password")
def change_password(body: dict, user=Depends(current_user), s=Depends(db)):
    if not check_pw(body.get("current_password", ""), user.password_hash):
        raise HTTPException(400, "Current password is wrong")
    if len(body.get("new_password", "")) < 8: raise HTTPException(400, "New password must be at least 8 characters")
    user.password_hash = hash_pw(body["new_password"]); s.commit(); return {"ok": True}
@app.delete("/api/forms/{fid}/responses/{rid}")
def delete_response(fid: str, rid: str, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid)
    r = s.query(FormResponse).filter_by(id=rid, form_id=f.id).first()
    if not r: raise HTTPException(404, "Response not found")
    s.delete(r); s.commit(); return {"ok": True}
@app.delete("/api/forms/{fid}")
def delete_form(fid: str, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); s.delete(f); audit(s, user, "delete_form", f.title); s.commit(); return {"ok": True}
@app.post("/api/forms/{fid}/status")
def set_status(fid: str, body: dict, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); st = body.get("status")
    if st == "published":
        if not (f.title or "").strip() or f.title.strip().lower() == "untitled form":
            raise HTTPException(400, "Form name is compulsory. Please enter a form name before publishing.")
        if not [q for sec in f.sections for q in sec.questions if q.qtype != "section_heading"]:
            raise HTTPException(400, "Add at least one question before publishing.")
    if st not in ("draft", "published", "closed"): raise HTTPException(400, "Invalid status")
    if st == "published" and not any(sec.questions for sec in f.sections):
        raise HTTPException(400, "Add at least one question before publishing")
    f.status = st; _pub_cache.pop(f.slug, None); audit(s, user, f"form_{st}", f.title); s.commit()
    return {"status": f.status, "slug": f.slug, "public_url": f"/forms/{f.slug}"}
@app.post("/api/forms/{fid}/duplicate")
def duplicate_form(fid: str, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); data = form_out(s, f)
    nf = Form(institution_id=user.institution_id, owner_id=user.id, slug=slugify(f.title + " copy"))
    s.add(nf); s.flush()
    save_form_body(s, nf, FormIn(title=f.title + " (copy)", description=f.description,
        theme=data["theme"], settings=data["settings"], audience=data["audience"],
        sections=[SectionIn(title=sec["title"], description=sec["description"],
            questions=[QuestionIn(**{k: q.get(k) for k in QuestionIn.model_fields if k != "id"}) for q in sec["questions"]])
            for sec in data["sections"]]))
    s.commit(); return form_out(s, nf)
@app.get("/api/public/forms/{slug}/qr.svg")
def form_qr(slug: str, request: Request, s=Depends(db)):
    f = (s.query(Form).options(selectinload(Form.sections).selectinload(Section.questions))
         .filter_by(slug=slug).first())
    if not f: raise HTTPException(404, "Form not found")
    url = str(request.base_url) + f"forms/{f.slug}"
    try:
        import qrcode, qrcode.image.svg
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgImage)
        buf = io.BytesIO(); img.save(buf)
        return Response(buf.getvalue(), media_type="image/svg+xml")
    except Exception:
        return Response(f"<svg xmlns='http://www.w3.org/2000/svg'><text>{url}</text></svg>", media_type="image/svg+xml")

# ---------- public student form ----------
def public_form(s, slug):
    f = (s.query(Form).options(selectinload(Form.sections).selectinload(Section.questions))
         .filter_by(slug=slug).first())
    if not f: raise HTTPException(404, "Form not found")
    return f
def form_open(f, s):
    st = jload(f.settings, {})
    if f.status != "published": return "This form is not accepting responses."
    if st.get("accepting") is False: return "Responses are turned off for this form."
    n = now().replace(tzinfo=None)
    for key, msg in [("start_at", "This form has not opened yet."), ("end_at", "This form has closed.")]:
        if st.get(key):
            try:
                t = datetime.fromisoformat(st[key].replace("Z", "+00:00")).replace(tzinfo=None)
                if key == "start_at" and n < t: return msg
                if key == "end_at" and n > t: return msg
            except Exception: pass
    if st.get("response_limit") and s.query(FormResponse).filter_by(form_id=f.id).count() >= int(st["response_limit"]):
        return "Response limit reached for this form."
    return None
@app.get("/api/public/forms/{slug}")
def get_public(slug: str, s=Depends(db)):
    import time as _t, copy as _copy
    hit = _pub_cache.get(slug)
    if hit and _t.time() - hit[0] < 60:
        data = _copy.deepcopy(hit[1])
    else:
        f = public_form(s, slug); data = form_out(s, f, public=True)
        data["closed_reason"] = form_open(f, s)
        _pub_cache[slug] = (_t.time(), _copy.deepcopy(data))
    if (data.get("settings") or {}).get("shuffle"):
        import random
        for sec in data["sections"]: random.shuffle(sec["questions"])
    return data
@app.post("/api/upload")
async def upload_auth(file: UploadFile = File(...), user=Depends(current_user)):
    return await upload(file)
@app.get("/uploads/{name}")
def serve_upload(name: str):
    path = (UPLOAD_DIR / Path(name).name)
    if not path.exists(): raise HTTPException(404, "File not found")
    return FileResponse(path)
@app.post("/api/public/upload")
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024: raise HTTPException(400, f"File larger than {MAX_UPLOAD_MB} MB")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".pdf", ".doc", ".docx", ".txt", ".png", ".jpg", ".jpeg", ".zip"):
        raise HTTPException(400, "File type not allowed")
    name = uuid.uuid4().hex + ext; UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOAD_DIR / name).write_bytes(data)
    return {"file": name, "original": file.filename, "size": len(data), "url": "/uploads/" + name}
def score_answer(q, value):
    correct = [str(c).strip().lower() for c in jload(q.correct, [])]
    if not correct: return None, None
    vals = value if isinstance(value, list) else [value]
    vals = [str(v).strip().lower() for v in vals if str(v).strip()]
    if not vals: return False, 0
    if q.qtype in ("checkboxes",):
        ok = set(vals) == set(correct)
        partial = len(set(vals) & set(correct)) / len(correct) if correct else 0
        return ok, round(q.marks * partial, 2) if partial and not ok else (q.marks if ok else -abs(q.negative_marks or 0))
    ok = vals[0] in correct
    return ok, q.marks if ok else -abs(q.negative_marks or 0)
@app.post("/api/public/forms/{slug}/submit")
def submit(slug: str, body: SubmitIn, s=Depends(db)):
    f = public_form(s, slug); reason = form_open(f, s)
    if reason: raise HTTPException(400, reason)
    st = jload(f.settings, {})
    aud = jload(f.audience, {}) or {}
    atype = aud.get("type", "anyone")
    if atype == "class" and aud.get("classes") and body.class_name not in aud["classes"]:
        raise HTTPException(403, "This form is only for class(es): " + ", ".join(aud["classes"]))
    if atype == "department" and aud.get("departments") and body.department not in aud["departments"]:
        raise HTTPException(403, "This form is only for department(s): " + ", ".join(aud["departments"]))
    if atype == "selected" and aud.get("emails") and body.student_email.lower() not in [e.lower() for e in aud["emails"]]:
        raise HTTPException(403, "This form is only for selected students. Use your invited email.")
    dom = (st.get("allowed_domain") or "").strip().lower().lstrip("@")
    if dom and not body.student_email.strip().lower().endswith("@" + dom):
        raise HTTPException(403, f"Only college email accounts (@{dom}) can attend this test. Personal email (Gmail etc.) is not allowed.")
    allowed = [e.strip().lower() for e in (st.get("allowed_emails") or []) if e.strip()]
    if allowed and body.student_email.strip().lower() not in allowed:
        raise HTTPException(403, "Only selected students can attend this test. Your email is not in the allowed list.")
    if st.get("access_code") and body.access_code.strip() != str(st["access_code"]).strip():
        raise HTTPException(403, "Wrong access code. Ask your staff for the correct code.")
    if st.get("collect_name") is not False and not body.student_name.strip():
        raise HTTPException(400, "Your full name is compulsory.")
    if st.get("collect_register") and not body.register_number.strip():
        raise HTTPException(400, "Register number is compulsory.")
    if st.get("one_response", True if st.get("quiz") else False):
        dup = s.query(FormResponse).filter_by(form_id=f.id).filter(
            (FormResponse.student_email == body.student_email) & (body.student_email != "") |
            (FormResponse.register_number == body.register_number) & (body.register_number != "")).first()
        if dup: raise HTTPException(400, "You have already attended this test. Only one attempt is allowed.")
    questions = [q for sec in f.sections for q in sec.questions]
    for q in questions:
        v = body.answers.get(q.id)
        if q.required and q.qtype != "section_heading" and v in (None, "", []):
            raise HTTPException(400, f"Please answer: {q.title}")
        val = jload(q.validation, {}) or {}
        if isinstance(v, str) and v:
            if val.get("min_length") and len(v) < int(val["min_length"]):
                raise HTTPException(400, f"{q.title}: minimum {val['min_length']} characters")
            if val.get("max_length") and len(v) > int(val["max_length"]):
                raise HTTPException(400, f"{q.title}: maximum {val['max_length']} characters")
            if val.get("pattern"):
                try:
                    if not re.fullmatch(val["pattern"], v):
                        raise HTTPException(400, f"{q.title}: format is not valid")
                except re.error: pass
    r = FormResponse(form_id=f.id, student_name=body.student_name, student_email=body.student_email,
                     register_number=body.register_number, class_name=body.class_name,
                     department=body.department, tab_switches=body.tab_switches, edit_token=secrets.token_urlsafe(24))
    s.add(r); s.flush()
    total = sum(q.marks for q in questions if jload(q.correct, [])) if st.get("quiz") else None
    score = 0.0
    for q in questions:
        v = body.answers.get(q.id, "")
        ok, awarded = score_answer(q, v) if st.get("quiz") else (None, None)
        if awarded: score += awarded
        s.add(Answer(response_id=r.id, question_id=q.id, value=json.dumps(v), is_correct=ok, awarded=awarded))
    if st.get("quiz"): r.score, r.total_marks = max(score, 0), total
    notify(s, f.institution_id, f.owner_id,
           f"New response on '{f.title}' from {body.student_name or body.register_number or 'a student'}")
    s.commit()
    owner = s.get(User, f.owner_id)
    if owner: send_email(owner.email, f"New response: {f.title}",
                         f"{body.student_name} ({body.register_number}) submitted '{f.title}'.")
    show = st.get("quiz") and (st.get("show_results") == "immediate" or f.results_released)
    return {"ok": True, "response_id": r.id, "edit_token": r.edit_token if st.get("allow_edit") else None, "confirmation": st.get("confirmation") or "Your response has been recorded.",
            "score": r.score if show else None, "total_marks": r.total_marks if show else None,
            "percent": round(r.score / r.total_marks * 100, 1) if show and r.total_marks else None}

@app.get("/api/public/responses/{rid}")
def get_own_response(rid: str, token: str = "", s=Depends(db)):
    r = s.get(FormResponse, rid)
    if not r or not token or not hmac.compare_digest(r.edit_token or "", token):
        raise HTTPException(403, "Invalid edit link")
    f = s.get(Form, r.form_id)
    if not jload(f.settings, {}).get("allow_edit"): raise HTTPException(403, "Editing is not allowed for this form")
    return {"slug": f.slug, "student_name": r.student_name, "student_email": r.student_email,
            "register_number": r.register_number, "tab_switches": r.tab_switches or 0, "class_name": r.class_name, "department": r.department,
            "answers": {a.question_id: jload(a.value, "") for a in r.answers}}
@app.put("/api/public/responses/{rid}")
def edit_own_response(rid: str, body: SubmitIn, token: str = "", s=Depends(db)):
    r = s.get(FormResponse, rid)
    if not r or not token or not hmac.compare_digest(r.edit_token or "", token):
        raise HTTPException(403, "Invalid edit link")
    f = s.get(Form, r.form_id); st = jload(f.settings, {})
    if not st.get("allow_edit"): raise HTTPException(403, "Editing is not allowed for this form")
    if form_open(f, s): raise HTTPException(400, form_open(f, s))
    questions = [q for sec in f.sections for q in sec.questions]
    for q in questions:
        if q.required and q.qtype != "section_heading" and body.answers.get(q.id) in (None, "", []):
            raise HTTPException(400, f"Please answer: {q.title}")
    for a in list(r.answers): s.delete(a)
    s.flush(); score = 0.0
    for q in questions:
        v = body.answers.get(q.id, "")
        ok, awarded = score_answer(q, v) if st.get("quiz") else (None, None)
        if awarded: score += awarded
        s.add(Answer(response_id=r.id, question_id=q.id, value=json.dumps(v), is_correct=ok, awarded=awarded))
    if st.get("quiz"): r.score = max(score, 0)
    r.student_name, r.student_email = body.student_name, body.student_email
    r.register_number, r.class_name, r.department = body.register_number, body.class_name, body.department
    notify(s, f.institution_id, f.owner_id, f"Response edited on '{f.title}' by {body.student_name}")
    s.commit(); return {"ok": True, "response_id": r.id}
@app.get("/api/notifications")
def notifications(user=Depends(current_user), s=Depends(db)):
    rows = s.query(Notification).filter_by(user_id=user.id).order_by(Notification.created_at.desc()).limit(50).all()
    return {"unread": sum(not r.is_read for r in rows),
            "items": [{"id": r.id, "message": r.message, "is_read": r.is_read, "at": str(r.created_at)} for r in rows]}
@app.post("/api/notifications/read")
def notifications_read(user=Depends(current_user), s=Depends(db)):
    for r in s.query(Notification).filter_by(user_id=user.id, is_read=False): r.is_read = True
    s.commit(); return {"ok": True}

# ---------- responses & analytics ----------
def response_out(s, f, r):
    qmap = {q.id: q for sec in f.sections for q in sec.questions}
    return {"id": r.id, "student_name": r.student_name, "student_email": r.student_email,
      "register_number": r.register_number, "tab_switches": r.tab_switches or 0, "class_name": r.class_name, "score": r.score,
      "total_marks": r.total_marks, "percent": round(r.score/r.total_marks*100,1) if r.score is not None and r.total_marks else None,
      "pass": (r.score/r.total_marks*100 >= float(jload(f.settings,{}).get("pass_percent",40))) if r.score is not None and r.total_marks else None,
      "submitted_at": str(r.submitted_at),
      "answers": [{"question_id": a.question_id, "question": qmap[a.question_id].title if a.question_id in qmap else "",
                   "qtype": qmap[a.question_id].qtype if a.question_id in qmap else "",
                   "value": jload(a.value, ""), "is_correct": a.is_correct, "awarded": a.awarded,
                   "marks": qmap[a.question_id].marks if a.question_id in qmap else None,
                   "correct": jload(qmap[a.question_id].correct, []) if a.question_id in qmap else []} for a in r.answers]}
@app.get("/api/forms/{fid}/responses")
def responses(fid: str, q: str = "", user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid)
    rows = s.query(FormResponse).filter_by(form_id=f.id).order_by(FormResponse.submitted_at.desc()).all()
    if q: rows = [r for r in rows if q.lower() in (r.student_name + r.student_email + r.register_number).lower()]
    scored = [r for r in rows if r.score is not None and r.total_marks]
    qstats = []
    for sec in f.sections:
        for qq in sec.questions:
            ans = [a for r in rows for a in r.answers if a.question_id == qq.id]
            vals = {}
            for a in ans:
                v = jload(a.value, "")
                for x in (v if isinstance(v, list) else [v]):
                    if x not in ("", None): vals[str(x)] = vals.get(str(x), 0) + 1
            qstats.append({"question_id": qq.id, "question": qq.title, "qtype": qq.qtype,
                "answered": len([a for a in ans if jload(a.value,"") not in ("",[],None)]),
                "correct": sum(a.is_correct is True for a in ans), "values": vals})
    return {"total": len(rows), "average_score": round(sum(r.score for r in scored)/len(scored),2) if scored else None,
      "average_percent": round(sum(r.score/r.total_marks*100 for r in scored)/len(scored),1) if scored else None,
      "pass_count": sum(r.score/r.total_marks*100 >= float(jload(f.settings,{}).get("pass_percent",40)) for r in scored),
      "question_stats": qstats, "responses": [response_out(s, f, r) for r in rows]}
@app.post("/api/forms/{fid}/responses/{rid}/evaluate")
def evaluate(fid: str, rid: str, body: dict, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); r = s.get(FormResponse, rid)
    if not r or r.form_id != f.id: raise HTTPException(404, "Response not found")
    for qid, marks in (body.get("awarded") or {}).items():
        a = s.query(Answer).filter_by(response_id=rid, question_id=qid).first()
        if a: a.awarded = float(marks)
    r.score = sum(a.awarded or 0 for a in r.answers)
    if not r.total_marks:
        r.total_marks = sum(q.marks for sec in f.sections for q in sec.questions)
    s.commit(); return response_out(s, f, r)
@app.get("/api/forms/{fid}/responses/{rid}/certificate.pdf")
def certificate(fid: str, rid: str, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid)
    r = s.query(FormResponse).filter_by(id=rid, form_id=f.id).first()
    if not r: raise HTTPException(404, "Response not found")
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas
    buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=landscape(A4)); W, H = landscape(A4)
    c.setStrokeColorRGB(0.06, 0.46, 0.43); c.setLineWidth(4); c.rect(36, 36, W-72, H-72)
    c.setFillColorRGB(0.04, 0.15, 0.25); c.setFont("Helvetica-Bold", 30)
    c.drawCentredString(W/2, H-130, "Certificate of Achievement")
    c.setFont("Helvetica", 16); c.drawCentredString(W/2, H-180, "This is to certify that")
    c.setFont("Helvetica-Bold", 26); c.drawCentredString(W/2, H-225, r.student_name or "Student")
    c.setFont("Helvetica", 16)
    pct = round(r.score/r.total_marks*100, 1) if r.score is not None and r.total_marks else "-"
    c.drawCentredString(W/2, H-270, f"has successfully completed '{f.title}'")
    c.drawCentredString(W/2, H-305, f"Score: {r.score} / {r.total_marks}  ({pct}%)   Register No: {r.register_number}")
    c.setFont("Helvetica", 12); c.drawCentredString(W/2, 90, "Powered by SmartForm AI")
    c.showPage(); c.save()
    return Response(buf.getvalue(), media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename=certificate-{r.register_number or rid[:8]}.pdf"})
@app.post("/api/forms/{fid}/release-results")
def release(fid: str, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); f.results_released = True
    for r in s.query(FormResponse).filter_by(form_id=f.id):
        stu = s.query(User).filter_by(email=r.student_email).first() if r.student_email else None
        if stu: notify(s, f.institution_id, stu.id, f"Results released for '{f.title}'")
        send_email(r.student_email, f"Results released: {f.title}",
                   f"Your score: {r.score}/{r.total_marks}" if r.score is not None else "Results are now available.")
    s.commit(); return {"ok": True}
@app.get("/api/forms/{fid}/export")
def export(fid: str, format: str = "csv", user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid)
    rows = sorted(s.query(FormResponse).filter_by(form_id=f.id).all(),
                  key=lambda r: (r.score is None, -(r.score or 0)))
    questions = [q for sec in f.sections for q in sec.questions if q.qtype != "section_heading"]
    header = ["Rank","Name","Email","Register No","Class","Submitted","Score","Total","Percent","Result"] + [q.title for q in questions]
    data = []
    for i, r in enumerate(rows, 1):
        amap = {a.question_id: jload(a.value, "") for a in r.answers}
        data.append([i, r.student_name, r.student_email, r.register_number, r.class_name, str(r.submitted_at),
                     r.score, r.total_marks, round(r.score/r.total_marks*100,1) if r.score is not None and r.total_marks else "",
                     "" if not (r.score is not None and r.total_marks) else
                     ("Pass" if r.score/r.total_marks*100 >= float(jload(f.settings,{}).get("pass_percent",40)) else "Fail")]
                    + [", ".join(map(str, amap.get(q.id))) if isinstance(amap.get(q.id), list) else amap.get(q.id, "") for q in questions])
    fname = re.sub(r"[^a-z0-9]+","-",f.title.lower()).strip("-") or "responses"
    if format == "xlsx":
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active; ws.append(header)
        for row in data: ws.append(row)
        buf = io.BytesIO(); wb.save(buf)
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename={fname}.xlsx"})
    if format == "pdf":
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.platypus import SimpleDocTemplate, Table, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet
        buf = io.BytesIO(); doc = SimpleDocTemplate(buf, pagesize=landscape(A4))
        tbl = Table([[str(c)[:40] for c in header]] + [[str(c)[:40] for c in row] for row in data], repeatRows=1)
        doc.build([Paragraph(f.title, getSampleStyleSheet()["Title"]), Spacer(1,12), tbl])
        return Response(buf.getvalue(), media_type="application/pdf",
                        headers={"Content-Disposition": f"attachment; filename={fname}.pdf"})
    out = io.StringIO(); w = csv.writer(out); w.writerow(header); w.writerows(data)
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={fname}.csv"})

# ---------- templates & question bank ----------
@app.get("/api/templates")
def templates(user=Depends(current_user), s=Depends(db)):
    return [{"id": t.id, "name": t.name, "category": t.category, "data": jload(t.data, {})}
            for t in s.query(Template).filter(Template.institution_id == user.institution_id)]
@app.post("/api/templates/from-form/{fid}")
def save_template(fid: str, body: dict, user=Depends(current_user), s=Depends(db)):
    f = own_form(s, user, fid); data = form_out(s, f)
    t = Template(institution_id=user.institution_id, owner_id=user.id,
                 name=body.get("name") or f.title, category="My templates", data=json.dumps(data))
    s.add(t); s.commit(); return {"id": t.id, "name": t.name}
@app.get("/api/bank")
def bank(q: str = "", subject: str = "", difficulty: str = "", user=Depends(current_user), s=Depends(db)):
    rows = s.query(BankQuestion).filter_by(institution_id=user.institution_id).all()
    out = []
    for b in rows:
        d = jload(b.data, {})
        if q and q.lower() not in (d.get("title","") + b.topic + b.tags).lower(): continue
        if subject and subject.lower() not in b.subject.lower(): continue
        if difficulty and difficulty != b.difficulty: continue
        out.append({"id": b.id, "subject": b.subject, "unit": b.unit, "topic": b.topic,
                    "difficulty": b.difficulty, "tags": b.tags, "question": d})
    return out
@app.post("/api/bank")
def bank_add(body: dict, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    qs = body.get("questions") or [body.get("question") or body]
    ids = []
    for q in qs:
        b = BankQuestion(institution_id=user.institution_id, owner_id=user.id,
            subject=body.get("subject") or q.get("subject",""), unit=body.get("unit",""),
            topic=body.get("topic") or q.get("topic",""), difficulty=body.get("difficulty") or q.get("difficulty",""),
            tags=body.get("tags",""), data=json.dumps(q))
        s.add(b); s.flush(); ids.append(b.id)
    s.commit(); return {"ids": ids, "count": len(ids)}
@app.delete("/api/bank/{bid}")
def bank_del(bid: str, user=Depends(current_user), s=Depends(db)):
    b = s.get(BankQuestion, bid)
    if not b or b.institution_id != user.institution_id: raise HTTPException(404, "Not found")
    s.delete(b); s.commit(); return {"ok": True}

# ---------- AI: local bulk parser (zero tokens) ----------
OPT_RE = re.compile(r"^\s*\(?([A-Ha-h])[\)\.\:]\s*(.+)$")
Q_RE = re.compile(r"^\s*(?:Q(?:uestion)?\s*)?\d+\s*[\)\.\:]\s*(.+)$", re.I)
ANS_RE = re.compile(r"^\s*(?:answer|ans|correct answer|key)\s*[:\-]\s*(.+)$", re.I)
MARKS_RE = re.compile(r"[\[\(]\s*(\d+(?:\.\d+)?)\s*marks?\s*[\]\)]", re.I)
def parse_questions_text(text):
    """Deterministic parser: no AI call, no tokens. Handles numbered questions,
    A-D options, answer keys, marks, true/false and descriptive questions."""
    blocks, cur = [], None
    pending_letter = None
    answer_key = {}
    kept = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        km = re.match(r"^\s*(?:answers?|answer key|key)\s*[:\-]\s*((?:\d+\s*[-\.:)]?\s*[A-Ha-h][\s,;]*)+)$", raw.strip(), re.I)
        if km:
            for num, letter in re.findall(r"(\d+)\s*[-\.:)]?\s*([A-Ha-h])", km.group(1)):
                answer_key[int(num)] = letter.upper()
            continue
        kept.append(raw)
    for raw in kept:
        line = raw.strip()
        if not line: continue
        lone = re.match(r"^\(?([A-Ha-h])\)?[\).\:]?$", line)
        if lone and cur is not None:
            pending_letter = lone.group(1).upper(); continue
        if pending_letter and cur is not None:
            opt = line.strip("*✓ ").strip()
            starred = line.endswith("*") or line.endswith("✓")
            cur["options"].append(opt); cur["_letters"][pending_letter] = opt
            if starred: cur["correct"].append(opt)
            pending_letter = None; continue
        markers = list(re.finditer(r"(?:^|\s)([A-Ha-h])[\)\.]\s+", line))
        if len(markers) >= 2 and [m.group(1).upper() for m in markers] == [chr(65 + i) for i in range(len(markers))]:
            head = line[:markers[0].start()].strip()
            head = re.sub(r"^(?:Q(?:uestion)?\s*)?\d+\s*[\)\.\:]\s*", "", head, flags=re.I)
            if head:
                cur = {"title": head, "options": [], "_letters": {}, "correct": [],
                       "marks": 1, "difficulty": "", "warnings": []}
                blocks.append(cur)
            if cur is not None:
                for i, m in enumerate(markers):
                    end = markers[i + 1].start() if i + 1 < len(markers) else len(line)
                    opt = line[m.end():end].strip(" ,;")
                    if opt:
                        cur["options"].append(opt)
                        cur["_letters"][m.group(1).upper()] = opt
            continue
        # Inline pipe format: "3. Question text | Option A | Option B | ..."
        pipe_parts = [p.strip() for p in line.split("|")] if "|" in line else []
        if len(pipe_parts) >= 3 and pipe_parts[0] and all(pipe_parts[1:]):
            head = re.sub(r"^(?:Q(?:uestion)?\s*)?\d+\s*[\)\.\:]\s*", "", pipe_parts[0], flags=re.I)
            if head != pipe_parts[0] or "?" in pipe_parts[0]:
                cur = {"title": head, "options": [], "_letters": {}, "correct": [],
                       "marks": 1, "difficulty": "", "warnings": []}
                blocks.append(cur)
                for i, opt in enumerate(pipe_parts[1:]):
                    cur["options"].append(opt); cur["_letters"][chr(65 + i)] = opt
                continue
        if "|" in line and cur is not None and not cur["options"] and len(line.split("|")) >= 2:
            for i, part in enumerate(line.split("|")):
                opt = part.strip()
                if opt:
                    cur["options"].append(opt); cur["_letters"][chr(65 + i)] = opt
            continue
        qm, om, am = Q_RE.match(line), OPT_RE.match(line), ANS_RE.match(line)
        if qm and not (cur and cur["options"] and len(line) < 4):
            cur = {"title": qm.group(1).strip(), "options": [], "_letters": {}, "correct": [],
                   "marks": 1, "difficulty": "", "warnings": []}
            blocks.append(cur); continue
        if cur is None:
            cur = {"title": line, "options": [], "_letters": {}, "correct": [], "marks": 1,
                   "difficulty": "", "warnings": []}; blocks.append(cur); continue
        if am:
            val = am.group(1).strip()
            letters = re.findall(r"[A-Ha-h]", val)
            if len(val) <= 12 and letters:
                cur["_answer_letters"] = [l.upper() for l in letters]
            else:
                cur["correct"] = [val]
            continue
        if om and len(om.group(2)) > 0:
            opt = om.group(2).strip()
            starred = opt.endswith("*") or opt.endswith("✓") or opt.startswith("*")
            opt = opt.strip("*✓ ").strip()
            cur["options"].append(opt); cur["_letters"][om.group(1).upper()] = opt
            if starred: cur["correct"].append(opt)
            continue
        if cur["options"]:
            cur["options"][-1] += " " + line
        else:
            cur["title"] += " " + line
    seen, out = set(), []
    for idx, b in enumerate(blocks, start=1):
        if idx in answer_key and answer_key[idx] in b.get("_letters", {}):
            b.setdefault("_answer_letters", []).append(answer_key[idx])
    for b in blocks:
        m = MARKS_RE.search(b["title"])
        if m: b["marks"] = float(m.group(1)); b["title"] = MARKS_RE.sub("", b["title"]).strip()
        for letter in b.pop("_answer_letters", []):
            if letter in b["_letters"]: b["correct"].append(b["_letters"][letter])
        b.pop("_letters", None)
        opts = b["options"]
        if len(opts) >= 2:
            b["qtype"] = "checkboxes" if len(b["correct"]) > 1 else "multiple_choice"
        elif re.search(r"\btrue or false\b|\btrue/false\b", b["title"], re.I):
            b["qtype"] = "multiple_choice"; b["options"] = ["True", "False"]
        elif re.search(r"_{3,}|\bfill in the blank", b["title"], re.I):
            b["qtype"] = "short_answer"
        elif re.search(r"^(explain|describe|discuss|write|elaborate)", b["title"], re.I) or len(b["title"]) > 140:
            b["qtype"] = "paragraph"
        else:
            b["qtype"] = "short_answer"
        if b["qtype"] in ("multiple_choice", "checkboxes") and len(b["options"]) < 2:
            b["warnings"].append("Choice question has fewer than 2 options")
        if len(b["title"]) < 3: b["warnings"].append("Question text looks too short / malformed")
        key = re.sub(r"\W+", "", b["title"].lower())
        b["duplicate"] = key in seen; seen.add(key)
        if b["duplicate"]: b["warnings"].append("Duplicate of an earlier question")
        b.setdefault("required", True); b.setdefault("description", ""); b.setdefault("columns", [])
        b.setdefault("negative_marks", 0)
        out.append(b)
    return out

# ---------- AI provider (only when key configured) ----------
def ai_key():
    return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") if AI_PROVIDER == "gemini" else os.getenv("OPENAI_API_KEY")
def check_quota(s, user):
    cfg = s.get(AIConfig, user.institution_id) or AIConfig(institution_id=user.institution_id)
    day_ago = now() - timedelta(days=1)
    today = s.query(AIUsage).filter(AIUsage.user_id == user.id, AIUsage.created_at >= day_ago.replace(tzinfo=None),
                                    AIUsage.cached == False).count()  # noqa: E712 - cached calls are free
    minute_ago = (now() - timedelta(minutes=1)).replace(tzinfo=None)
    last_min = s.query(AIUsage).filter(AIUsage.user_id == user.id, AIUsage.created_at >= minute_ago,
                                       AIUsage.cached == False).count()  # noqa: E712
    if last_min >= AI_PER_MINUTE_LIMIT:
        raise HTTPException(429, "Too many AI calls in a minute. Wait a bit — this protects your free quota.")
    if today >= (user.ai_daily_limit or 20):
        raise HTTPException(429, "Your daily AI request limit is reached. Manual creation still works.")
    month_tokens = s.query(func.coalesce(func.sum(AIUsage.input_tokens + AIUsage.output_tokens), 0)).filter(
        AIUsage.institution_id == user.institution_id).scalar() or 0
    if month_tokens >= cfg.monthly_token_limit:
        raise HTTPException(429, "Institution monthly AI token limit reached.")
    return cfg
def call_ai(s, user, feature, prompt, max_output=None):
    """One batched structured-JSON call. Cache-first: identical requests cost
    0 tokens. Estimate guard + quotas protect free-tier token allowances."""
    prompt = re.sub(r"\s+", " ", prompt).strip()  # normalised -> better cache hits, fewer tokens
    cache_key = hashlib.sha256((AI_PROVIDER + AI_MODEL + prompt).encode()).hexdigest()
    hit = s.get(AICache, cache_key)
    if hit:
        s.add(AIUsage(institution_id=user.institution_id, user_id=user.id, feature=feature,
                      provider=AI_PROVIDER, model=AI_MODEL, cached=True)); s.commit()
        return jload(hit.result, {}), True
    key = ai_key()
    if not key:
        raise HTTPException(503, f"AI is not configured on the server (set {'GEMINI_API_KEY' if AI_PROVIDER=='gemini' else 'OPENAI_API_KEY'}). "
                                 "Manual form creation and paste-import parsing still work without AI.")
    if len(prompt) > AI_MAX_INPUT_CHARS:
        raise HTTPException(400, "Input too large for one AI call (token protection). Split it into smaller batches.")
    check_quota(s, user)
    out_cap = min(AI_MAX_OUTPUT_TOKENS, max_output or AI_MAX_OUTPUT_TOKENS)
    try:
        if AI_PROVIDER == "gemini":
            r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{AI_MODEL}:generateContent",
                params={"key": key}, timeout=90, json={"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": out_cap,
                                     "temperature": 0.4}})
            r.raise_for_status(); data = r.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            usage = data.get("usageMetadata", {})
            tin, tout = usage.get("promptTokenCount", len(prompt)//4), usage.get("candidatesTokenCount", len(text)//4)
        else:
            r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=90,
                headers={"Authorization": f"Bearer {key}"},
                json={"model": AI_MODEL, "response_format": {"type": "json_object"},
                      "max_tokens": out_cap, "temperature": 0.4,
                      "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status(); data = r.json()
            text = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            tin, tout = usage.get("prompt_tokens", len(prompt)//4), usage.get("completion_tokens", len(text)//4)
    except HTTPException: raise
    except Exception as e:
        raise HTTPException(502, f"AI provider call failed: {type(e).__name__}. Nothing was added; try again or create manually.")
    try: result = json.loads(text)
    except Exception: raise HTTPException(502, "AI returned invalid JSON. Nothing was added; please retry.")
    cost = round(tin * 0.0000003 + tout * 0.0000012, 6)  # rough small-model estimate
    s.add(AIUsage(institution_id=user.institution_id, user_id=user.id, feature=feature, provider=AI_PROVIDER,
                  model=AI_MODEL, input_tokens=tin, output_tokens=tout, estimated_cost_usd=cost))
    s.add(AICache(key=cache_key, result=json.dumps(result))); s.commit()
    return result, False

@app.post("/api/ai/parse-file")
async def parse_file(file: UploadFile = File(...), user=Depends(current_user)):
    require(user, ["admin", "faculty"])
    data = await file.read()
    if len(data) > 10*1024*1024: raise HTTPException(400, "File larger than 10 MB")
    name = (file.filename or "").lower()
    if name.endswith(".docx"):
        import zipfile, io as _io, xml.etree.ElementTree as ET
        try:
            z = zipfile.ZipFile(_io.BytesIO(data)); xml = z.read("word/document.xml")
        except Exception: raise HTTPException(400, "Could not read this Word file. Save it as .docx and try again.")
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        root = ET.fromstring(xml); lines = []
        for para in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
            t = "".join(n.text or "" for n in para.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"))
            lines.append(t)
        text = "\n".join(lines)
    elif name.endswith((".txt", ".md")):
        text = data.decode("utf-8", "ignore")
    else:
        raise HTTPException(400, "Please upload a Word (.docx) or text (.txt) file.")
    qs = parse_questions_text(text)
    return {"questions": qs, "count": len(qs), "tokens_used": 0, "source": "word-file-local-parser"}
@app.post("/api/ai/import")
def ai_import(body: ImportIn, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    if len(body.text) > AI_MAX_INPUT_CHARS * 3: raise HTTPException(400, "Text too large; import in batches of up to ~100 questions.")
    if body.use_ai:
        local = parse_questions_text(body.text)
        if local and not any(q["warnings"] for q in local):
            return {"questions": local, "source": "local_parser", "cached": False, "tokens_used": 0,
                    "note": "Local parse was clean, so AI was skipped to save your tokens (0 used)."}
        prompt = ("Parse these exam questions into JSON {\"questions\":[{\"title\":str,\"qtype\":\"multiple_choice|checkboxes|short_answer|paragraph\","
                  "\"options\":[str],\"correct\":[str],\"marks\":number,\"difficulty\":str,\"warnings\":[str]}]}. "
                  "Preserve original wording. Only set correct if an answer key is explicitly present, else []. No explanations.\n\n" + body.text[:AI_MAX_INPUT_CHARS])
        result, cached = call_ai(s, user, "import", prompt, max_output=3000)
        qs = result.get("questions", [])
        for q in qs: q.setdefault("required", True); q.setdefault("duplicate", False)
        return {"questions": qs, "source": "ai", "cached": cached, "tokens_used": 0 if cached else None}
    qs = parse_questions_text(body.text)   # local, zero tokens
    return {"questions": qs, "source": "local_parser", "cached": False, "tokens_used": 0,
            "note": "Parsed locally with 0 AI tokens. Tick 'Use AI refinement' only for messy text."}
@app.post("/api/ai/generate")
def ai_generate(body: GenerateIn, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin", "faculty"])
    cfg = check_quota(s, user)
    count = max(1, min(body.count, cfg.max_questions_per_generation, 30))
    type_map = {"mcq": "multiple_choice", "true_false": "multiple_choice", "short_answer": "short_answer",
                "long_answer": "paragraph", "fill_blanks": "short_answer", "multiple_select": "checkboxes"}
    qtype = type_map.get(body.qtype, body.qtype)
    extra = "Each question exactly 4 options, one correct." if qtype == "multiple_choice" and body.qtype != "true_false" else \
            "Options must be [\"True\",\"False\"]." if body.qtype == "true_false" else \
            "4 options, 2 correct answers." if qtype == "checkboxes" else "No options; give the expected answer in correct."
    prompt = (f"Generate {count} {body.difficulty} exam questions in {body.language}. Subject: {body.subject}. "
              f"Topic: {body.topic}. Unit: {body.unit}. {body.description[:600]} {extra} "
              f"Return ONLY JSON {{\"questions\":[{{\"title\":str,\"qtype\":\"{qtype}\",\"options\":[str],\"correct\":[str],\"marks\":{body.marks},\"difficulty\":\"{body.difficulty}\"}}]}}")
    result, cached = call_ai(s, user, "generate", prompt, max_output=200 + 140 * count)
    qs = result.get("questions", [])[:count]
    for q in qs:
        q["required"] = True; q.setdefault("subject", body.subject); q.setdefault("topic", body.topic)
    if not qs: raise HTTPException(502, "AI returned no questions. Nothing was added.")
    return {"questions": qs, "cached": cached}
@app.post("/api/ai/regenerate-one")
def ai_regen(body: dict, user=Depends(current_user), s=Depends(db)):
    gen = GenerateIn(subject=body.get("subject",""), topic=body.get("topic") or body.get("title",""),
                     count=1, qtype=body.get("qtype","multiple_choice"), difficulty=body.get("difficulty","Medium"))
    return ai_generate(gen, user, s)
@app.get("/api/ai/usage")
def ai_usage(user=Depends(current_user), s=Depends(db)):
    q = s.query(AIUsage).filter_by(institution_id=user.institution_id)
    if user.role != "admin": q = q.filter_by(user_id=user.id)
    rows = q.order_by(AIUsage.created_at.desc()).all()
    cfg = s.get(AIConfig, user.institution_id)
    by_feature, by_user = {}, {}
    for r in rows:
        by_feature[r.feature] = by_feature.get(r.feature, 0) + 1
        by_user[r.user_id] = by_user.get(r.user_id, 0) + r.input_tokens + r.output_tokens
    names = {u.id: u.name for u in s.query(User).filter_by(institution_id=user.institution_id)}
    return {"configured": bool(ai_key()), "provider": AI_PROVIDER, "model": AI_MODEL,
      "total_requests": len(rows), "input_tokens": sum(r.input_tokens for r in rows),
      "output_tokens": sum(r.output_tokens for r in rows),
      "estimated_cost_usd": round(sum(r.estimated_cost_usd for r in rows), 4),
      "cached_requests": sum(r.cached for r in rows), "by_feature": by_feature,
      "by_faculty": {names.get(k, k): v for k, v in by_user.items()},
      "monthly_token_limit": cfg.monthly_token_limit if cfg else None,
      "tokens_remaining": max(0, (cfg.monthly_token_limit if cfg else 500000) - sum(r.input_tokens + r.output_tokens for r in rows)),
      "recent": [{"feature": r.feature, "model": r.model, "input_tokens": r.input_tokens,
                  "output_tokens": r.output_tokens, "cached": r.cached, "at": str(r.created_at)} for r in rows[:20]]}
@app.put("/api/ai/config")
def ai_config(body: dict, user=Depends(current_user), s=Depends(db)):
    require(user, ["admin"])
    cfg = s.get(AIConfig, user.institution_id) or AIConfig(institution_id=user.institution_id)
    for k in ("daily_request_limit", "monthly_token_limit", "max_questions_per_generation"):
        if k in body: setattr(cfg, k, int(body[k]))
    s.add(cfg); s.commit(); return {"ok": True}

@app.get("/api/health")
def health(): return {"ok": True, "ai_configured": bool(ai_key()), "provider": AI_PROVIDER, "model": AI_MODEL}

# ---------- frontend ----------
FRONT = BASE / "frontend" / "index.html"
_front_cache = FRONT.read_text() if FRONT.exists() else "<h1>SmartForm AI API running</h1>"
@app.get("/")
@app.get("/forms/{slug}")
def index(slug: str = ""):
    return HTMLResponse(_front_cache, headers={"Cache-Control": "public, max-age=60, stale-while-revalidate=300"})

if __name__ == "__main__":
    import uvicorn; uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
