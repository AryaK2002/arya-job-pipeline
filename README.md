
# Daily Job Discovery and Application Preparation

A review-first job discovery and application preparation pipeline powered by Python and the Gemini API.

The pipeline searches for relevant opportunities, evaluates candidate-role fit, assesses work location and sponsorship information, and prepares tailored CVs and cover letters.

**It does not automatically fill or submit job applications.**

## Candidate and search preferences

The candidate profile is maintained in `master_profile.json`.

The search covers:

- Technical Program Management and Program Management
- Product Management and Product Operations
- Solutions Engineering and Customer Engineering
- AI Governance and Responsible AI
- Software Engineering and Applied AI
- Implementation, Deployment and Technical Consulting

The configured locations include India, the United States, the United Kingdom, Europe, Singapore, Canada, Australia and remote opportunities.

The pipeline considers relevant roles across approximately 0–3 years of experience and may include flexible 3–5 year roles.

Salary is informational and is not an automatic rejection criterion.

Sponsorship is classified as:
- Confirmed available
- Explicitly unavailable
- Not mentioned
- Not required

An unmentioned sponsorship policy is not treated as confirmed sponsorship or as automatic rejection.

## How the pipeline works

### Stage 1 — Job discovery

Sources currently include:
- Remotive
- Arbeitnow
- Indeed through JobSpy

LinkedIn scraping is disabled by default because repeated rate-limit blocks were observed.

JobSpy searches are capped and rotated across days to avoid making hundreds of requests in a single run.

### Stage 2 — AI evaluation

Gemini evaluates:
- Role and experience fit
- Transferable skills
- Seniority alignment
- Work location and eligibility
- Sponsorship evidence
- Listed compensation

The minimum match score is read from `target_preferences.min_match_score` in `master_profile.json`.

### Stage 3 — Application preparation

For relevant roles, the pipeline generates:
- A tailored CV in PDF and HTML formats
- A tailored cover letter
- An application tracking entry
- A consolidated list of relevant matches

All generated materials must be reviewed before applying.

### Stage 4 — Human application

The candidate opens the original application link, reviews the generated materials, completes any required forms, handles any human verification, and submits the application manually.

The repository does not automate CAPTCHA, login or anti-bot challenges.

## GitHub Actions setup

The recommended execution environment is GitHub Actions.

1. Keep this repository **private** because the candidate profile and generated application documents contain personal information.
2. Open **Settings → Secrets and variables → Actions**.
3. Add a repository secret named `GEMINI_API_KEY`.
4. Paste the Gemini API key as the secret value.
5. Open the **Actions** tab.
6. Select **Daily Job Discovery and Application Preparation**.
7. Use **Run workflow** to start a manual run.

The workflow is also scheduled for approximately 9:00 AM India time every day.

Manual runs allow you to configure:
- Maximum AI evaluations
- Maximum JobSpy searches

The initial defaults are 25 evaluations and 20 searches.

## Output files

Generated files are stored under `output/`.

| File | Purpose |
|---|---|
| `discovered_jobs.json` | Newly discovered job listings |
| `applications_log.csv` | Evaluations and prepared application records |
| `top_matches.md` | Phone-friendly shortlist of relevant matches |
| `*.pdf` | Tailored CVs |
| `*.html` | HTML versions of tailored CVs |
| `*_cover_letter.txt` | Tailored cover letters |

The workflow commits generated output to the private repository.

## Local execution

Install Python 3.11 and the dependencies:

```bash
python -m venv .venv

# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
```

Set the Gemini API key as an environment variable.

```bash
# macOS / Linux
export GEMINI_API_KEY="YOUR_API_KEY"

# Windows PowerShell
$env:GEMINI_API_KEY = "YOUR_API_KEY"
```

Run discovery and preparation:

```bash
python run_autonomous.py \
  --hours-old 24 \
  --max-evaluate 25 \
  --max-searches 20 \
  --results-per-query 10
```

To inspect the available arguments:

```bash
python run_autonomous.py --help
```

To evaluate a single job description:

```bash
python job_pipeline.py \
  --jd-file sample_jds/sample_eu_role.txt \
  --job-url "https://example.com/job"
```

## Rate limits and troubleshooting

### Job-board rate limits

A job board may return HTTP 429 or block automated requests.

The pipeline stops its JobSpy search loop when it detects a block rather than repeatedly retrying the same source.

Direct job-board APIs are attempted independently.

### Gemini rate limits

Transient Gemini rate limits are retried with increasing wait times.

Check the Gemini API key, quota and model availability if evaluations continue to fail.

### Missing application materials

Check the GitHub Actions log for the first failed validation or generation step.

The workflow validates Python syntax, profile JSON and required imports before starting discovery.

## Security

- Never commit API keys or tokens.
- Keep `master_profile.json` private.
- Keep generated CVs, cover letters and application logs private.
- Store `GEMINI_API_KEY` in GitHub Actions Secrets.
- Review sponsorship and work-authorization claims before applying.
- No application is submitted automatically.
