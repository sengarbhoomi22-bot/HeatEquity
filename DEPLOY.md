# Deploying HeatEquity (Render Backend + Vercel Frontend)

HeatEquity separates its FastAPI geospatial backend (Render) from its React + Vite + Leaflet frontend (Vercel). No Earth Engine or Planetary Computer API keys are required.

---

## 1. Backend on Render (Web Service)

1. Create a **New Web Service** connected to your GitHub repository on branch `heatmap` (or target deployment branch).
2. Configure the service settings:
   - **Root Directory:** `.` *(repository root)*
   - **Runtime:** `Python 3`
   - **Build Command:**
     ```bash
     pip install -r requirements.txt
     ```
   - **Start Command:**
     ```bash
     uvicorn backend.app:app --host 0.0.0.0 --port $PORT
     ```
   - **Health Check Path:** `/api/health`
3. **Environment Variables (Render):**
   | Variable | Required | Example / Description |
   | :--- | :--- | :--- |
   | `ALLOWED_ORIGINS` | **Yes** | Comma-separated allowed frontend origins, e.g. `https://heatequity.vercel.app` (`http://localhost:5173` and `http://localhost:5174` are always allowed automatically). |
   | `PORT` | Auto | Provided automatically by Render (`backend/app.py` also defaults to `8000` if run via `python -m backend.app`). |
   | `PYTHON_VERSION` | Recommended | `3.12.10` |
4. **First-Boot & Storage Behavior:**
   - If `data/scenes/latest.json` is absent on boot, the backend sets `/api/health` to `{"status": "processing first scene"}` while it fetches, QA-masks, and independently verifies (`verify_lst.py`) the newest usable Landsat 8/9 scene (~1–3 minutes). The frontend automatically polls `/api/health` and loads the map once ready.
   - *(Optional)* Mount a Render **Persistent Disk** at `/opt/render/project/src/data/scenes` (e.g., 2 GB) to preserve processed scene archives across restarts.

---

## 2. Frontend on Vercel

1. Create a **New Project** connected to your GitHub repository.
2. Configure the build settings:
   - **Framework Preset:** `Vite`
   - **Root Directory:** `frontend`
   - **Build Command:** `npm run build`
   - **Output Directory:** `dist`
3. **Environment Variables (Vercel):**
   | Variable | Required | Example / Description |
   | :--- | :--- | :--- |
   | `VITE_API_URL` | **Yes (prod)** | Your Render backend base URL with no trailing slash, e.g. `https://heatequity-api.onrender.com`. Leave unset locally so Vite proxies `/api` to `http://127.0.0.1:8000`. |
4. After Vercel deploys and assigns your production domain (e.g. `https://heatequity.vercel.app`), add that exact URL to `ALLOWED_ORIGINS` in Render and redeploy/restart Render if needed.

---

## 3. Running Locally

```powershell
# Terminal 1: Backend (binds 0.0.0.0:$PORT, defaults to 8000)
.venv\Scripts\python.exe -m backend.app

# Terminal 2: Frontend (VITE_API_URL unset -> uses Vite proxy /api -> 127.0.0.1:8000)
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173`.
