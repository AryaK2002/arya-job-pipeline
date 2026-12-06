# Fully Autonomous Daily Job Application Pipeline (Gemini API + Python)

An end-to-end, zero-manual-review job application pipeline pre-populated with **Arya Kanta's** CV, visa guardrails, Cost-of-Living (COL) adjusted compensation bands anchored to **₹30–35 LPA in India**, and built-in daily schedulers.

## Option A: Run Every Day in the Cloud (Recommended — Works Even When Laptop Is Off)
1. Push this folder to a **private** GitHub repository.
2. Go to **Settings → Secrets and variables → Actions → New repository secret**, and add `GEMINI_API_KEY`.
3. Done — `.github/workflows/daily_apply.yml` automatically runs every day at **9:00 AM IST**, scrapes jobs posted in the last 24 hours, filters/tailors/submits headlessly, and commits `output/applications_log.csv` back to the repo so it never double-applies. You can also trigger a test run anytime under the **Actions** tab (**Run workflow**).

## Option B: Run Every Day Locally (Windows / macOS / Linux)
1. **Install dependencies**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   playwright install chromium
   ```
2. **Install the daily 9:00 AM scheduler**
   - **macOS / Linux:**
     ```bash
     export GEMINI_API_KEY="your_api_key_here"
     bash schedulers/install_cron_mac_linux.sh 9 0
     ```
   - **Windows (PowerShell):**
     ```powershell
     [Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "your_api_key_here", "User")
     $env:GEMINI_API_KEY = "your_api_key_here"
     .\schedulers\install_windows_task.ps1 -RunTime "09:00"
     ```

## Manual Test Run
```bash
python3 job_pipeline.py --demo
python3 run_autonomous.py --max-submissions 10 --hours-old 24
```
