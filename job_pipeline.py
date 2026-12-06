"""
Stage 2 & 3 Job Application Automation Pipeline
- Stage 2: Visa, COL-adjusted compensation, and role-fit gatekeeper (Gemini API + Pydantic)
- Stage 3: Persona-aligned CV JSON tailoring, HTML/WeasyPrint PDF compilation, and 150-word cover letter
- Logging: Deduplicated tracking in applications_log.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from google import genai
from google.genai import types
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
PROFILE_PATH = BASE_DIR / "master_profile.json"
TEMPLATE_DIR = BASE_DIR / "templates"
OUTPUT_DIR = BASE_DIR / "output"
LOG_PATH = OUTPUT_DIR / "applications_log.csv"

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

RegionCode = Literal[
    "IN_LOCAL",
    "REMOTE_INDIA_USD",
    "NO_NORWAY",
    "EU_WEST_NORTH",
    "EU_SOUTH_EAST",
    "CH_SWITZERLAND",
    "UK",
    "US",
    "CA_CANADA",
    "SG_SINGAPORE",
]


class JobEvaluation(BaseModel):
    company_name: str = Field(description="Normalized company name from the JD.")
    role_title: str = Field(description="Exact job title from the JD.")
    match_score: int = Field(ge=0, le=100, description="Overall fit score (0-100).")
    work_mode: Literal["ONSITE_VISA_SPONSORED", "REMOTE_INDIA_ELIGIBLE", "REJECT"] = Field(
        description=(
            "ONSITE_VISA_SPONSORED if relocation/visa sponsorship is supported (or role is in India); "
            "REMOTE_INDIA_ELIGIBLE if hiring remotely in India or globally via EOR; "
            "REJECT if existing EU/US/UK work authorization is required without sponsorship OR listed pay is >15% below regional COL target."
        )
    )
    region_code: RegionCode = Field(
        description="Compensation region code from compensation_targets.col_adjusted_by_region matching the role's pay location."
    )
    listed_salary_summary: str = Field(
        description="Salary range stated in the JD, or 'Not listed'."
    )
    meets_comp_floor: bool = Field(
        description="True if salary is not listed OR meets/exceeds 85% of the regional COL-adjusted minimum; False if clearly below."
    )
    visa_evidence: str = Field(
        description="Exact verbatim quote from the JD supporting work_mode, or 'Not explicitly stated'."
    )
    target_persona: Literal["AI_GOVERNANCE", "TPM_SOLUTIONS", "AI_SWE"] = Field(
        description="Best matching persona for tailoring Arya's CV."
    )
    rationale: str = Field(description="2-sentence justification for the score, compensation check, and work_mode.")


class TailoredBullet(BaseModel):
    label: str = Field(description="Concise 2-4 word bold lead-in label.")
    text: str = Field(description="Impact bullet aligned to the JD without inventing skills or metrics.")


class TailoredExperience(BaseModel):
    company: str
    title: str
    location: str
    dates: str
    bullets: list[TailoredBullet] = Field(min_length=2, max_length=5)


class SkillGroup(BaseModel):
    label: str
    skills: list[str]


class TailoredApplication(BaseModel):
    headline: str = Field(description="One-line tailored CV headline.")
    summary: str = Field(description="2-3 sentence tailored professional summary grounded in verified metrics.")
    experience: list[TailoredExperience]
    skill_groups: list[SkillGroup]
    cover_letter: str = Field(
        description=(
            "Concise 3-paragraph European-style cover letter (~150 words): "
            "(1) why this company/role, (2) Microsoft AI/TPM/SWE fit with real metrics, "
            "(3) relocation or India-remote readiness."
        )
    )


def load_profile(path: Path = PROFILE_PATH) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", name.strip()).strip("_")
    return cleaned or "Company"


def get_expected_salary_string(profile: dict, region_code: str) -> str:
    bands = profile["compensation_targets"]["col_adjusted_by_region"]
    band = bands.get(region_code, bands["IN_LOCAL"])
    return f"{band['midpoint']:,} {band['currency']} per year (range: {band['min']:,}-{band['max']:,} {band['currency']})"


def load_seen_urls() -> set[str]:
    if not LOG_PATH.exists():
        return set()
    seen: set[str] = set()
    with LOG_PATH.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            url = (row.get("job_url") or "").strip()
            status = (row.get("status") or "").strip()
            if url and status != "ERROR_AUTOFILL":
                seen.add(url)
    return seen


def evaluate_job(client: genai.Client, profile: dict, jd_text: str, model: str = DEFAULT_MODEL) -> JobEvaluation:
    """Stage 2: Score job fit, verify visa/India-remote eligibility, and enforce COL-adjusted pay floor."""
    prompt = f"""
You are a strict automated recruiting gatekeeper for Arya Kanta.
Evaluate the job description below against Arya's master profile, work-authorization rules, and COL-adjusted compensation targets.

CRITICAL GATEKEEPING RULES:
1. Arya is based in India and open to onsite/hybrid/remote roles anywhere in India OR internationally with visa sponsorship/relocation.
2. Mark work_mode as "REJECT" ONLY if the JD EXPLICITLY states no visa sponsorship is offered, requires citizenship/security clearance, or explicitly mandates existing local EU/EEA/UK/US work authorization.
3. If an international onsite/hybrid JD does NOT mention visa sponsorship either way, treat it as eligible and mark work_mode as "ONSITE_VISA_SPONSORED" (still answer ATS sponsorship questions honestly). Any India-based role (any city) is also "ONSITE_VISA_SPONSORED".
4. Mark work_mode as "REMOTE_INDIA_ELIGIBLE" if it allows remote work from India or worldwide.
5. Map the role to the closest region_code in compensation_targets.col_adjusted_by_region.
6. If the JD states a salary range whose maximum is >15% below that region's COL-adjusted minimum, set meets_comp_floor=false and work_mode="REJECT". If salary is unstated, set meets_comp_floor=true.
7. Choose target_persona: "AI_GOVERNANCE", "TPM_SOLUTIONS", or "AI_SWE".

MASTER PROFILE (JSON):
{json.dumps(profile, indent=2)}

JOB DESCRIPTION:
{jd_text}
"""
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=JobEvaluation,
            temperature=0.1,
        ),
    )
    return JobEvaluation.model_validate_json(response.text)


def tailor_cv_and_cover_letter(
    client: genai.Client,
    profile: dict,
    evaluation: JobEvaluation,
    jd_text: str,
    model: str = DEFAULT_MODEL,
) -> TailoredApplication:
    """Stage 3: Select/rephrase bullets and draft a 150-word cover letter without hallucinating."""
    persona_cfg = profile["target_personas"][evaluation.target_persona]
    prompt = f"""
You are an expert technical CV editor tailoring Arya Kanta's 1-page resume for {evaluation.company_name} ({evaluation.role_title}).

STRICT TRUTHFULNESS & 1-PAGE RULES:
1. NEVER invent employers, technologies, certifications, or quantitative metrics not present in the master profile.
2. Preserve exact verified metrics from the master profile (50+ enterprise orgs, 47% traffic increase, 95 Reqnroll scenarios / 70% manual validation reduction, 50% faster TTD, 35% faster delivery, 50% lower reply-drafting effort, 37 customers / 10+ partners).
3. Select the top 4-5 bullets for Microsoft Software Engineer and both bullets for Microsoft Software Engineering Intern so the rendered CV fits cleanly on 1 A4 page.
4. Follow the selected persona: {evaluation.target_persona} — {persona_cfg['summary_focus']}
5. Write a concise 3-paragraph cover letter (~150 words total) suited for European/global hiring teams.

MASTER PROFILE (JSON):
{json.dumps(profile, indent=2)}

JOB EVALUATION:
{evaluation.model_dump_json(indent=2)}

JOB DESCRIPTION:
{jd_text}
"""
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TailoredApplication,
            temperature=0.2,
        ),
    )
    return TailoredApplication.model_validate_json(response.text)


def render_cv_pdf(profile: dict, tailored: TailoredApplication, company_name: str) -> Path:
    """Render HTML via Jinja2 and compile to PDF with WeasyPrint (falls back to HTML if WeasyPrint missing)."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=True)
    template = env.get_template("cv_template.html")
    html_str = template.render(
        personal=profile["personal"],
        education=profile["education"],
        achievements=profile["achievements_and_entrepreneurship"],
        tailored=tailored.model_dump(),
    )

    stem = f"Arya_Kanta_{sanitize_filename(company_name)}"
    html_path = OUTPUT_DIR / f"{stem}.html"
    pdf_path = OUTPUT_DIR / f"{stem}.pdf"
    html_path.write_text(html_str, encoding="utf-8")

    try:
        from weasyprint import HTML  # type: ignore
        HTML(string=html_str, base_url=str(TEMPLATE_DIR)).write_pdf(str(pdf_path))
        return pdf_path
    except ImportError:
        print("[WARN] WeasyPrint not installed; saved HTML instead:", html_path)
        return html_path


def append_application_log(
    evaluation: JobEvaluation,
    job_url: str,
    expected_salary: str,
    cv_path: str,
    cover_letter_path: str,
    status: str,
    notes: str = "",
) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    file_exists = LOG_PATH.exists()
    fieldnames = [
        "timestamp_utc",
        "company_name",
        "role_title",
        "job_url",
        "match_score",
        "work_mode",
        "region_code",
        "expected_salary",
        "target_persona",
        "visa_evidence",
        "status",
        "cv_file",
        "cover_letter_file",
        "notes",
    ]
    with LOG_PATH.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "company_name": evaluation.company_name,
                "role_title": evaluation.role_title,
                "job_url": job_url,
                "match_score": evaluation.match_score,
                "work_mode": evaluation.work_mode,
                "region_code": evaluation.region_code,
                "expected_salary": expected_salary,
                "target_persona": evaluation.target_persona,
                "visa_evidence": evaluation.visa_evidence,
                "status": status,
                "cv_file": cv_path,
                "cover_letter_file": cover_letter_path,
                "notes": notes,
            }
            
        )
    rebuild_top_matches_md(min_score=70)


def rebuild_top_matches_md(min_score: int = 70) -> None:
    """Write a clean phone-friendly Markdown table of all roles scoring >= min_score."""
    if not LOG_PATH.exists():
        return
    rows = []
    with LOG_PATH.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                if int(r.get("match_score") or 0) >= min_score:
                    rows.append(r)
            except ValueError:
                continue
    rows.sort(key=lambda r: (int(r.get("match_score") or 0), r.get("timestamp_utc") or ""), reverse=True)
    lines = [
        f"# Top Matches (Score >= {min_score})",
        "",
        "| Score | Company | Role | Region | Status | Apply | CV |",
        "|---:|---|---|---|---|---|---|",
    ]
    for r in rows:
        url = r.get("job_url") or ""
        link = f"[Apply]({url})" if url.startswith("http") else "-"
        cv = f"[PDF]({r['cv_file']})" if r.get("cv_file") else "-"
        lines.append(
            f"| {r['match_score']} | {r['company_name']} | {r['role_title']} | {r['region_code']} | {r['status']} | {link} | {cv} |"
        )
    (OUTPUT_DIR / "top_matches.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    

def process_single_jd(jd_text: str, job_url: str = "", min_score: int = 75) -> dict | None:
    """Evaluate and tailor a single JD; returns package dict if qualified, else None."""
    if not os.getenv("GEMINI_API_KEY"):
        raise EnvironmentError("Set GEMINI_API_KEY in your environment before running this script.")

    profile = load_profile()
    client = genai.Client()

    evaluation = evaluate_job(client, profile, jd_text)
    expected_salary = get_expected_salary_string(profile, evaluation.region_code)

    if evaluation.work_mode == "REJECT" or not evaluation.meets_comp_floor or evaluation.match_score < min_score:
        reason = f"DISCARDED (score={evaluation.match_score}, mode={evaluation.work_mode}, comp_ok={evaluation.meets_comp_floor})"
        append_application_log(evaluation, job_url, expected_salary, "", "", reason, evaluation.rationale)
        print(f"-> {evaluation.company_name} | {evaluation.role_title}: {reason}")
        return None

    tailored = tailor_cv_and_cover_letter(client, profile, evaluation, jd_text)
    cv_artifact = render_cv_pdf(profile, tailored, evaluation.company_name)
    stem = f"Arya_Kanta_{sanitize_filename(evaluation.company_name)}"
    cl_path = OUTPUT_DIR / f"{stem}_cover_letter.txt"
    cl_path.write_text(tailored.cover_letter, encoding="utf-8")

    return {
        "evaluation": evaluation,
        "expected_salary": expected_salary,
        "cv_path": cv_artifact,
        "cover_letter_path": cl_path,
        "job_url": job_url,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 2 & 3 Gemini Filtering + CV Tailoring")
    parser.add_argument("--jd-file", type=Path, help="Path to a plain-text job description file.")
    parser.add_argument("--job-url", type=str, default="", help="Original ATS/job board URL.")
    parser.add_argument("--min-score", type=int, default=75, help="Minimum fit score threshold (default: 75).")
    parser.add_argument("--demo", action="store_true", help="Run with the bundled sample EU job description.")
    args = parser.parse_args()

    if args.demo:
        jd_text = (BASE_DIR / "sample_jds" / "sample_eu_role.txt").read_text(encoding="utf-8")
        res = process_single_jd(jd_text, job_url="https://example.com/jobs/ai-governance-tpm", min_score=args.min_score)
    elif args.jd_file:
        jd_text = args.jd_file.read_text(encoding="utf-8")
        res = process_single_jd(jd_text, job_url=args.job_url, min_score=args.min_score)
    else:
        parser.error("Provide --jd-file <path> or --demo.")

    if res:
        append_application_log(
            res["evaluation"],
            res["job_url"],
            res["expected_salary"],
            res["cv_path"].name,
            res["cover_letter_path"].name,
            "TAILORED_READY",
            res["evaluation"].rationale,
        )
        print(f"-> Qualified! Expected Salary: {res['expected_salary']}")
        print(f"-> CV: {res['cv_path']} | Cover Letter: {res['cover_letter_path']}")


if __name__ == "__main__":
    main()
