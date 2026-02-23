"""
PDF Ninja — Production Backend
FastAPI + SQLite + Google OAuth + Razorpay + PDF Processing
"""

from fastapi import FastAPI, File, UploadFile, HTTPException, Depends, Request, Form
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, Boolean, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, Session
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from typing import Optional, List
import os, uuid, shutil, zipfile, io, httpx
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ─────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────
SECRET_KEY        = os.getenv("SECRET_KEY", "pdfninja-super-secret-2025")
ALGORITHM         = "HS256"
TOKEN_EXPIRE_MIN  = 60 * 24 * 7   # 7 days

GOOGLE_CLIENT_ID     = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI  = os.getenv("GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/google/callback")

RAZORPAY_KEY_ID     = os.getenv("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")

BASE_URL  = os.getenv("BASE_URL", "http://localhost:8000")
UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./pdfninja.db")

# ─────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    id            = Column(Integer, primary_key=True, index=True)
    email         = Column(String, unique=True, index=True)
    name          = Column(String)
    picture       = Column(String, nullable=True)
    google_id     = Column(String, unique=True, nullable=True)
    hashed_password = Column(String, nullable=True)
    is_pro        = Column(Boolean, default=False)
    pro_until     = Column(DateTime, nullable=True)
    files_today   = Column(Integer, default=0)
    last_reset    = Column(DateTime, default=datetime.utcnow)
    created_at    = Column(DateTime, default=datetime.utcnow)

class Payment(Base):
    __tablename__ = "payments"
    id             = Column(Integer, primary_key=True, index=True)
    user_id        = Column(Integer)
    razorpay_id    = Column(String)
    amount         = Column(Float)
    status         = Column(String, default="pending")
    created_at     = Column(DateTime, default=datetime.utcnow)

Base.metadata.create_all(bind=engine)

# ─────────────────────────────────────────
# AUTH HELPERS
# ─────────────────────────────────────────
pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

def create_token(data: dict):
    payload = data.copy()
    payload["exp"] = datetime.utcnow() + timedelta(minutes=TOKEN_EXPIRE_MIN)
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

def decode_token(token: str):
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_current_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    token = request.cookies.get("token") or request.headers.get("Authorization", "").replace("Bearer ", "")
    if not token:
        return None
    payload = decode_token(token)
    if not payload:
        return None
    user = db.query(User).filter(User.email == payload.get("email")).first()
    return user

def require_user(user: Optional[User] = Depends(get_current_user)):
    if not user:
        raise HTTPException(status_code=401, detail="Login required")
    return user

def check_limit(user: User, db: Session):
    """Reset daily counter + enforce free limits"""
    now = datetime.utcnow()
    if user.last_reset and (now - user.last_reset).days >= 1:
        user.files_today = 0
        user.last_reset = now
        db.commit()
    if not user.is_pro and user.files_today >= 3:
        raise HTTPException(status_code=403, detail="Free limit reached. Upgrade to Pro!")
    user.files_today += 1
    db.commit()

# ─────────────────────────────────────────
# APP
# ─────────────────────────────────────────
app = FastAPI(title="PDF Ninja API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")

# ─────────────────────────────────────────
# SERVE FRONTEND
# ─────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def serve_frontend():
    html_file = Path("static/index.html")
    if html_file.exists():
        return HTMLResponse(content=html_file.read_text())
    return HTMLResponse("<h1>PDF Ninja Loading...</h1>")

# ─────────────────────────────────────────
# GOOGLE OAUTH
# ─────────────────────────────────────────
@app.get("/auth/google")
async def google_login():
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="Google OAuth not configured")
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "offline",
    }
    from urllib.parse import urlencode
    url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
    return RedirectResponse(url)

@app.get("/auth/google/callback")
async def google_callback(code: str, db: Session = Depends(get_db)):
    async with httpx.AsyncClient() as client:
        # Exchange code for token
        token_res = await client.post("https://oauth2.googleapis.com/token", data={
            "code": code,
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "redirect_uri": GOOGLE_REDIRECT_URI,
            "grant_type": "authorization_code",
        })
        token_data = token_res.json()
        access_token = token_data.get("access_token")

        # Get user info
        user_res = await client.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {access_token}"}
        )
        info = user_res.json()

    email     = info.get("email")
    name      = info.get("name", email)
    picture   = info.get("picture", "")
    google_id = info.get("sub")

    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(email=email, name=name, picture=picture, google_id=google_id)
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        user.picture = picture
        user.google_id = google_id
        db.commit()

    token = create_token({"email": email, "name": name})
    response = RedirectResponse(url="/?loggedin=1")
    response.set_cookie("token", token, httponly=True, max_age=604800, samesite="lax")
    return response

@app.post("/auth/logout")
async def logout():
    response = JSONResponse({"message": "Logged out"})
    response.delete_cookie("token")
    return response

# ─────────────────────────────────────────
# USER INFO
# ─────────────────────────────────────────
@app.get("/api/me")
async def get_me(user: Optional[User] = Depends(get_current_user)):
    if not user:
        return {"logged_in": False}
    return {
        "logged_in": True,
        "name": user.name,
        "email": user.email,
        "picture": user.picture,
        "is_pro": user.is_pro,
        "files_today": user.files_today,
        "daily_limit": 999 if user.is_pro else 3,
    }

# ─────────────────────────────────────────
# PDF TOOLS
# ─────────────────────────────────────────

@app.post("/api/merge")
async def merge_pdfs(
    files: List[UploadFile] = File(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db)
):
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="At least 2 PDF files required")
    check_limit(user, db)

    try:
        import pypdf
        writer = pypdf.PdfWriter()
        for f in files:
            content = await f.read()
            reader = pypdf.PdfReader(io.BytesIO(content))
            for page in reader.pages:
                writer.add_page(page)

        out_path = UPLOAD_DIR / f"merged_{uuid.uuid4().hex}.pdf"
        with open(out_path, "wb") as out:
            writer.write(out)

        return FileResponse(
            path=str(out_path),
            filename="pdfninja_merged.pdf",
            media_type="application/pdf",
            background=None
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Merge failed: {str(e)}")


@app.post("/api/split")
async def split_pdf(
    file: UploadFile = File(...),
    pages: str = Form("all"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db)
):
    check_limit(user, db)
    try:
        import pypdf
        content = await file.read()
        reader = pypdf.PdfReader(io.BytesIO(content))
        total  = len(reader.pages)

        # Parse page ranges e.g. "1-3,5,7-9"
        selected = []
        if pages == "all":
            selected = list(range(total))
        else:
            for part in pages.split(","):
                part = part.strip()
                if "-" in part:
                    a, b = part.split("-")
                    selected += list(range(int(a)-1, min(int(b), total)))
                else:
                    idx = int(part) - 1
                    if 0 <= idx < total:
                        selected.append(idx)

        # Create zip of individual pages
        zip_path = UPLOAD_DIR / f"split_{uuid.uuid4().hex}.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for i, page_idx in enumerate(selected):
                writer = pypdf.PdfWriter()
                writer.add_page(reader.pages[page_idx])
                buf = io.BytesIO()
                writer.write(buf)
                zf.writestr(f"page_{page_idx+1}.pdf", buf.getvalue())

        return FileResponse(
            path=str(zip_path),
            filename="pdfninja_split.zip",
            media_type="application/zip"
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Split failed: {str(e)}")


@app.post("/api/compress")
async def compress_pdf(
    file: UploadFile = File(...),
    quality: str = Form("medium"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db)
):
    check_limit(user, db)
    try:
        import pypdf
        content = await file.read()
        original_size = len(content)

        reader = pypdf.PdfReader(io.BytesIO(content))
        writer = pypdf.PdfWriter()

        for page in reader.pages:
            page.compress_content_streams()
            writer.add_page(page)

        # Remove metadata to save space
        writer.add_metadata({})

        out_path = UPLOAD_DIR / f"compressed_{uuid.uuid4().hex}.pdf"
        with open(out_path, "wb") as out:
            writer.write(out)

        compressed_size = out_path.stat().st_size
        saved_pct = round((1 - compressed_size / original_size) * 100, 1)

        response = FileResponse(
            path=str(out_path),
            filename="pdfninja_compressed.pdf",
            media_type="application/pdf"
        )
        response.headers["X-Original-Size"]   = str(original_size)
        response.headers["X-Compressed-Size"] = str(compressed_size)
        response.headers["X-Saved-Percent"]   = str(saved_pct)
        return response
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Compress failed: {str(e)}")


@app.post("/api/pdf-to-word")
async def pdf_to_word(
    file: UploadFile = File(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db)
):
    check_limit(user, db)
    try:
        import pypdf
        from docx import Document
        from docx.shared import Pt

        content = await file.read()
        reader  = pypdf.PdfReader(io.BytesIO(content))

        doc = Document()
        doc.add_heading("PDF Ninja — Converted Document", 0)

        for i, page in enumerate(reader.pages):
            text = page.extract_text()
            if text:
                doc.add_heading(f"Page {i+1}", level=2)
                for line in text.split("\n"):
                    if line.strip():
                        para = doc.add_paragraph(line.strip())
                        para.style.font.size = Pt(11)
            doc.add_page_break()

        out_path = UPLOAD_DIR / f"converted_{uuid.uuid4().hex}.docx"
        doc.save(str(out_path))

        return FileResponse(
            path=str(out_path),
            filename="pdfninja_converted.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Conversion failed: {str(e)}")


# ─────────────────────────────────────────
# RAZORPAY PAYMENT
# ─────────────────────────────────────────
@app.post("/api/payment/create-order")
async def create_order(user: User = Depends(require_user)):
    if not RAZORPAY_KEY_ID:
        raise HTTPException(status_code=500, detail="Payment not configured")
    try:
        import razorpay
        client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))
        order = client.order.create({
            "amount": 29900,  # ₹299 in paise
            "currency": "INR",
            "receipt": f"pdfninja_{uuid.uuid4().hex[:8]}",
            "notes": {"email": user.email}
        })
        return {
            "order_id": order["id"],
            "amount": order["amount"],
            "currency": order["currency"],
            "key": RAZORPAY_KEY_ID
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/payment/verify")
async def verify_payment(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db)
):
    data = await request.json()
    try:
        import razorpay, hmac, hashlib
        generated = hmac.new(
            RAZORPAY_KEY_SECRET.encode(),
            f"{data['razorpay_order_id']}|{data['razorpay_payment_id']}".encode(),
            hashlib.sha256
        ).hexdigest()

        if generated != data.get("razorpay_signature"):
            raise HTTPException(status_code=400, detail="Payment verification failed")

        user.is_pro    = True
        user.pro_until = datetime.utcnow() + timedelta(days=30)
        db.commit()

        payment = Payment(
            user_id=user.id,
            razorpay_id=data["razorpay_payment_id"],
            amount=299,
            status="success"
        )
        db.add(payment)
        db.commit()

        return {"success": True, "message": "Pro activated!"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ─────────────────────────────────────────
# CLEANUP OLD FILES (run periodically)
# ─────────────────────────────────────────
@app.on_event("startup")
async def cleanup_old_files():
    import asyncio
    async def cleaner():
        while True:
            await asyncio.sleep(3600)  # every hour
            now = datetime.utcnow()
            for f in UPLOAD_DIR.iterdir():
                if f.is_file():
                    age = now - datetime.utcfromtimestamp(f.stat().st_mtime)
                    if age.seconds > 3600:
                        f.unlink(missing_ok=True)
    asyncio.create_task(cleaner())


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", 8000)), reload=False)
