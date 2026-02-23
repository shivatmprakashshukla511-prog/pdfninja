# PDF Ninja 🥷

Professional PDF Tools Suite — Merge, Split, Compress, Convert

## Tech Stack
- **Backend**: FastAPI (Python)
- **Frontend**: Pure HTML/CSS/JS
- **Auth**: Google OAuth 2.0
- **Payment**: Razorpay
- **Database**: SQLite (dev) / PostgreSQL (prod)
- **Deploy**: Render.com

## Project Structure
```
pdfninja/
├── main.py              ← FastAPI backend
├── static/
│   └── index.html       ← Complete frontend
├── requirements.txt
├── Procfile
└── .env.example
```

## Deployment Steps

### Step 1 — Google OAuth Setup
1. Go to console.cloud.google.com
2. Create new project → "PDF Ninja"
3. APIs & Services → OAuth consent screen → External
4. Credentials → Create OAuth 2.0 Client ID → Web application
5. Authorized redirect URIs → add your Render URL + /auth/google/callback
6. Copy Client ID and Secret

### Step 2 — Razorpay Setup
1. Go to dashboard.razorpay.com
2. Sign up → Activate account
3. Settings → API Keys → Generate
4. Copy Key ID and Secret

### Step 3 — GitHub
1. Create repo "pdfninja" on github.com
2. Upload all files

### Step 4 — Render Deploy
1. Go to render.com → New Web Service
2. Connect GitHub → select pdfninja repo
3. Build Command: pip install -r requirements.txt
4. Start Command: uvicorn main:app --host 0.0.0.0 --port $PORT
5. Add Environment Variables (from .env.example)
6. Deploy!

## Environment Variables
See .env.example for all required variables.
