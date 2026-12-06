"""
Stage 2 & 3 Job Application Pipeline

Stage 2:
- Broad role-fit evaluation using Gemini + Pydantic
- Supports all configured CV personas
- Separates sponsorship confirmed / unknown / unavailable
- Salary is informational, never an automatic rejection criterion
- Reads the minimum match score from master_profile.json
- Prevents duplicate processing using applications_log.csv

Stage 3:
- Persona-aligned CV tailoring
- Truthful, evidence-based bullet selection
- HTML and PDF generation
- Tailored cover letter generation

Safety:
- This script prepares application materials only.
- It does NOT submit job applications.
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
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from google import genai
from google.genai import types
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------
# PATHS AND CONFIGURATION
# ---------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
PROFILE_PATH = BASE_DIR / "master_profile.json"
TEMPLATE_DIR = BASE_DIR / "templates"
OUTPUT_DIR = BASE_DIR / "output"
LOG_PATH = OUTPUT_DIR / "applications_log.csv"

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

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

WorkMode = Literal[
    "INDIA_ONSITE_OR_HYBRID",
    "REMOTE_INDIA_ELIGIBLE",
    "ONSITE_SPONSORSHIP_CONFIRMED",
    "ONSITE_SPONSORSHIP_UNKNOWN",
    "REJECT",
]

SponsorshipStatus = Literal[
    "CONFIRMED_AVAILABLE",
    "EXPLICITLY_UNAVAILABLE",
    "NOT_MENTIONED",
    "NOT_REQUIRED",
]

TargetPersona = Literal[
    "AI_GOVERNANCE",
    "TPM_PROGRAM",
    "PRODUCT",
    "SOLUTIONS",
    "IMPLEMENTATION",
    "AI_SWE",
    "TPM_SOLUTIONS",
]


# ---------------------------------------------------------------------
# PYDANTIC MODELS
# ---------------------------------------------------------------------

class JobEvaluation(BaseModel):
    company_name: str = Field(
        description="Normalized company name from the job description."
    )

    role_title: str = Field(
        description="Exact job title from the job description."
    )

    match_score: int = Field(
        ge=0,
        le=100,
        description="Overall candidate-to-role fit score from 0 to 100."
    )

    work_mode: WorkMode = Field(
        description=(
            "INDIA_ONSITE_OR_HYBRID for India-based jobs. "
            "REMOTE_INDIA_ELIGIBLE only when remote work from India is explicitly permitted. "
            "ONSITE_SPONSORSHIP_CONFIRMED when international sponsorship is explicitly available. "
            "ONSITE_SPONSORSHIP_UNKNOWN when international sponsorship is not mentioned. "
            "REJECT only for explicit citizenship, security-clearance, or non-sponsorship restrictions "
            "that make the candidate ineligible."
        )
    )

    sponsorship_status: SponsorshipStatus = Field(
        description=(
            "CONFIRMED_AVAILABLE if the employer explicitly supports sponsorship; "
            "EXPLICITLY_UNAVAILABLE if it explicitly refuses sponsorship; "
            "NOT_MENTIONED if the JD is silent; "
            "NOT_REQUIRED for India-based roles."
        )
    )

    region_code: RegionCode = Field(
        description=(
            "Compensation region code from the candidate profile. "
            "Use the actual job's hiring/pay location where possible."
        )
    )

    listed_salary_summary: str = Field(
        description="Salary range in the JD, or 'Not listed'."
    )

    meets_comp_floor: bool = Field(
        description=(
            "Informational only. True if the salary is at or above the regional target; "
            "False if below. Missing salary should be True. "
            "This field MUST NOT determine rejection."
        )
    )

    visa_evidence: str = Field(
        description=(
            "Exact short quote from the JD supporting the sponsorship assessment, "
            "or 'Not explicitly stated'. Never invent evidence."
        )
    )

    target_persona: TargetPersona = Field(
        description="Best matching CV persona from the candidate's configured personas."
    )

    rationale: str = Field(
        description=(
            "Explain the match score, transferable experience, seniority fit, "
            "salary information and sponsorship status."
        )
    )


class TailoredBullet(BaseModel):
    label: str = Field(
        description="Concise 2-4 word bold lead-in label."
    )

    text: str = Field(
        description="Impact bullet aligned to the JD without inventing skills or metrics."
    )


class TailoredExperience(BaseModel):
    company: str
    title: str
    location: str
    dates: str

    bullets: list[TailoredBullet] = Field(
        min_length=2,
        max_length=5
    )


class SkillGroup(BaseModel):
    label: str
    skills: list[str]


class TailoredApplication(BaseModel):
    headline: str = Field(
        description="One-line tailored CV headline."
    )

    summary: str = Field(
        description="2-3 sentence tailored professional summary."
    )

    experience: list[TailoredExperience]

    skill_groups: list[SkillGroup]

    cover_letter: str = Field(
        description=(
            "A concise, tailored cover letter of approximately 150-200 words. "
            "Explain why the candidate fits this company and role using verified experience. "
            "Do not claim sponsorship or work authorization that has not been established."
        )
    )


# ---------------------------------------------------------------------
# PROFILE AND UTILITY FUNCTIONS
# ---------------------------------------------------------------------

def load_profile(path: Path = PROFILE_PATH) -> dict:
    """Load and validate the candidate profile JSON."""

    with path.open("r", encoding="utf-8") as file:
        profile = json.load(file)

    required_sections = [
        "personal",
        "compensation_targets",
        "work_authorization_guardrails",
        "target_personas",
        "target_preferences",
        "experience",
        "skills",
        "education",
    ]

    missing = [
        section for section in required_sections
        if section not in profile
    ]

    if missing:
        raise ValueError(
            f"master_profile.json is missing sections: {', '.join(missing)}"
        )

    return profile


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(
        r"[^A-Za-z0-9]+",
        "_",
        name.strip()
    ).strip("_")

    return cleaned or "Company"


def normalize_job_url(url: str) -> str:
    """Remove common tracking parameters to improve duplicate detection."""

    url = (url or "").strip()

    if not url:
        return ""

    try:
        parsed = urlsplit(url)

        tracking_prefixes = (
            "utm_",
            "ref",
            "source",
            "campaign",
            "trk",
        )

        filtered_params = [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith(tracking_prefixes)
        ]

        normalized_query = urlencode(filtered_params)

        return urlunsplit((
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            normalized_query,
            "",
        ))

    except Exception:
        return url


def get_minimum_match_score(
    profile: dict,
    override: int | None = None
) -> int:
    """Use the profile threshold unless the user supplies an override."""

    if override is not None:
        return override

    configured = profile.get(
        "target_preferences", {}
    ).get("min_match_score", 55)

    try:
        return max(0, min(100, int(configured)))
    except (TypeError, ValueError):
        return 55


def get_expected_salary_string(
    profile: dict,
    region_code: str
) -> str:
    """
    Return a salary reference for the relevant region.

    This is a planning reference, not a mandatory salary requirement.
    """

    bands = profile["compensation_targets"]["col_adjusted_by_region"]

    band = bands.get(region_code)

    if not band:
        band = bands["IN_LOCAL"]

    return (
        f"{band['midpoint']:,} {band['currency']} per year "
        f"(reference range: {band['min']:,}-{band['max']:,} "
        f"{band['currency']})"
    )


def load_seen_urls() -> set[str]:
    """Load previously processed job URLs."""

    if not LOG_PATH.exists():
        return set()

    seen: set[str] = set()

    with LOG_PATH.open(
        "r",
        encoding="utf-8",
        newline=""
    ) as file:

        for row in csv.DictReader(file):
            url = normalize_job_url(row.get("job_url", ""))

            status = (row.get("status") or "").strip()

            if url and status != "ERROR_AUTOFILL":
                seen.add(url)

    return seen


def is_duplicate_job(job_url: str) -> bool:
    if not job_url:
        return False

    normalized = normalize_job_url(job_url)

    return normalized in load_seen_urls()


# ---------------------------------------------------------------------
# STAGE 2: JOB EVALUATION
# ---------------------------------------------------------------------

def evaluate_job(
    client: genai.Client,
    profile: dict,
    jd_text: str,
    model: str = DEFAULT_MODEL
) -> JobEvaluation:
    """
    Evaluate relevance, transferable skills, sponsorship and salary.

    Salary and unmentioned sponsorship are never automatic rejection reasons.
    """

    prompt = f"""
You are an expert recruiting evaluator assessing opportunities for Arya Kanta.

Your task is to identify genuinely relevant jobs, including opportunities
where the candidate's existing skills are transferable.

CANDIDATE CONTEXT:
- Based in Bengaluru, India.
- Software Engineer at Microsoft since July 2025.
- Previous Microsoft Software Engineering internship.
- Open to India, international relocation and eligible remote roles.
- Requires sponsorship for international relocation.
- Interested in technical program management, product, solutions,
  AI governance, software engineering, implementation, deployment,
  technical consulting and product operations.
- Prefers 0-3 years of experience.
- Consider 3-5 years when the requirements are flexible.
- Compensation is flexible for exceptional opportunities.

IMPORTANT REJECTION RULES:

1. DO NOT reject a role simply because its title differs from the target titles.
2. DO NOT reject a role because it requires 3-5 years if the requirements
   appear flexible or the candidate has relevant transferable experience.
3. DO NOT reject a role because sponsorship is not mentioned.
4. DO NOT assume sponsorship is available when the JD is silent.
5. DO NOT reject a role because salary is not listed.
6. DO NOT reject a role solely because salary is below the candidate's
   preferred regional compensation target.
7. DO NOT reject a role because the JD mentions preferred skills that
   the candidate does not possess.
8. DO NOT reject a role merely because the candidate has a different
   undergraduate specialization.
9. Reject only when the JD explicitly establishes a genuine disqualifier:
   citizenship-only eligibility, mandatory existing work authorization
   without sponsorship, an explicit refusal to sponsor when sponsorship
   is necessary, or a mandatory security clearance the candidate cannot hold.
10. If the JD is ambiguous, preserve the opportunity and explain the uncertainty.

WORK MODE CLASSIFICATION:

- INDIA_ONSITE_OR_HYBRID:
  The job is based in India.

- REMOTE_INDIA_ELIGIBLE:
  The employer explicitly allows the candidate to work remotely from India
  or the role is worldwide remote with India eligibility.

- ONSITE_SPONSORSHIP_CONFIRMED:
  The international role explicitly offers visa sponsorship or relocation support.

- ONSITE_SPONSORSHIP_UNKNOWN:
  The international role does not mention sponsorship either way.

- REJECT:
  There is an explicit, genuine eligibility restriction.

SPONSORSHIP STATUS:

- CONFIRMED_AVAILABLE: sponsorship is explicitly supported.
- EXPLICITLY_UNAVAILABLE: sponsorship is explicitly refused.
- NOT_MENTIONED: the JD does not say.
- NOT_REQUIRED: India-based role.

MATCH SCORING:

Score from 0 to 100.

Consider these dimensions:

- Relevant skills and transferable experience: 25 points.
- Responsibilities and ownership alignment: 20 points.
- Career direction and target role alignment: 20 points.
- Seniority and experience eligibility: 15 points.
- Industry, product and domain relevance: 10 points.
- Location and work authorization feasibility: 10 points.

Do not over-penalize missing preferred skills.

A job can be a strong match even if the candidate has not previously
held the exact job title.

ROLE FAMILIES TO CONSIDER:

- Technical Program Manager / Program Manager.
- Technical Project Manager.
- Product Manager / Associate Product Manager.
- Technical Product Manager.
- Product Operations.
- Solutions Engineer / Solutions Consultant.
- Customer Engineer / Customer Success Engineer.
- AI Governance / Responsible AI / AI Risk.
- Trust and Safety.
- Software Engineer / Full Stack / Backend.
- Applied AI Engineer.
- Implementation Engineer / Deployment Engineer.
- Technical Consultant / Professional Services Engineer.

PERSONA SELECTION:

Choose the closest configured persona:

- AI_GOVERNANCE
- TPM_PROGRAM
- PRODUCT
- SOLUTIONS
- IMPLEMENTATION
- AI_SWE
- TPM_SOLUTIONS

SALARY:

Use the relevant region's compensation target to assess salary.
Set meets_comp_floor to false if the disclosed maximum is below the target.
This is INFORMATIONAL ONLY. It must never cause rejection.

If salary is not disclosed, set meets_comp_floor to true.

SPONSORSHIP EVIDENCE:

Use a short exact quote from the JD where possible.
If the JD is silent, write "Not explicitly stated".

CANDIDATE MASTER PROFILE:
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


# ---------------------------------------------------------------------
# STAGE 3: CV AND COVER LETTER TAILORING
# ---------------------------------------------------------------------

def tailor_cv_and_cover_letter(
    client: genai.Client,
    profile: dict,
    evaluation: JobEvaluation,
    jd_text: str,
    model: str = DEFAULT_MODEL,
) -> TailoredApplication:
    """Generate a truthful, persona-specific CV and cover letter."""

    persona_cfg = profile["target_personas"].get(
        evaluation.target_persona
    )

    if not persona_cfg:
        raise ValueError(
            f"Persona '{evaluation.target_persona}' is missing "
            "from master_profile.json."
        )

    prompt = f"""
You are an expert CV editor and technical recruiter.

Create a tailored application for:

Company: {evaluation.company_name}
Role: {evaluation.role_title}

SELECTED PERSONA:
{evaluation.target_persona}

PERSONA HEADLINE:
{persona_cfg['headline']}

PERSONA SUMMARY FOCUS:
{persona_cfg['summary_focus']}

STRICT TRUTHFULNESS RULES:

1. Never invent employers, responsibilities, technologies, certifications,
   degrees, metrics, dates or achievements.
2. Use only facts contained in the master profile.
3. Preserve the meaning of every achievement.
4. Do not claim formal program management or product management job titles
   when the candidate has not held those titles.
5. You may emphasize relevant cross-functional execution, ownership,
   stakeholder communication, delivery and customer impact.
6. Do not add skills simply because they appear in the JD.
7. Do not fabricate visa status or work authorization.
8. Use relevant keywords from the JD naturally where supported by evidence.

EXPERIENCE SELECTION:

- Select the strongest 4-5 Microsoft Software Engineer bullets.
- Include both Microsoft internship bullets.
- Prioritize relevance to the selected role.
- Rephrase bullets for clarity and relevance without changing facts.
- Retain meaningful metrics.
- Avoid repeating the same achievement in multiple bullets.

VERIFIED METRICS INCLUDE:

- 50+ enterprise organizations.
- 47% increase in guardrail feature traffic.
- 95 functional test scenarios.
- 30+ self-authored test scenarios.
- 70% reduction in manual validation time.
- 5+ Sev2 incidents mitigated.
- Four release versions with permanent fixes.
- 50% reduction in time to detect issues.
- 10+ design sessions.
- Four AI productivity sessions for 25+ engineers.
- 35% reduction in own feature delivery time.
- 50% reduction in reply-drafting effort.
- 37 customers and 10+ partner organizations.

Do not force every metric into the CV.
Use only the metrics relevant to this role.

SKILLS:

Reorder skill groups to prioritize the JD.
Do not invent new skills or claim proficiency not established in the profile.

SUMMARY:

Write a concise, tailored 2-3 sentence summary.
Do not overstate the candidate's seniority.

COVER LETTER:

Write approximately 150-200 words.
Use three concise paragraphs:
1. Interest in the company and opportunity.
2. Relevant Microsoft experience and measurable impact.
3. Why the candidate can contribute to the role.

Avoid generic statements and exaggerated enthusiasm.
Do not claim sponsorship is available unless explicitly established.

MASTER PROFILE:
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


# ---------------------------------------------------------------------
# DOCUMENT GENERATION
# ---------------------------------------------------------------------

def build_application_stem(
    company_name: str,
    role_title: str
) -> str:
    company = sanitize_filename(company_name)
    role = sanitize_filename(role_title)

    return f"Arya_Kanta_{company}_{role}"


def render_cv_pdf(
    profile: dict,
    tailored: TailoredApplication,
    company_name: str,
    role_title: str = "Role"
) -> Path:
    """
    Render tailored CV using the existing Jinja2 template.

    If WeasyPrint is unavailable, retain the HTML version.
    """

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=True,
    )

    template = env.get_template("cv_template.html")

    html_str = template.render(
        personal=profile["personal"],
        education=profile["education"],
        achievements=profile["achievements_and_entrepreneurship"],
        tailored=tailored.model_dump(),
    )

    stem = build_application_stem(
        company_name,
        role_title
    )

    html_path = OUTPUT_DIR / f"{stem}.html"
    pdf_path = OUTPUT_DIR / f"{stem}.pdf"

    html_path.write_text(
        html_str,
        encoding="utf-8"
    )

    try:
        from weasyprint import HTML

        HTML(
            string=html_str,
            base_url=str(TEMPLATE_DIR)
        ).write_pdf(str(pdf_path))
        return pdf_path

    except ImportError:
        print(
            "[WARN] WeasyPrint is not installed. "
            f"HTML CV saved instead: {html_path}"
        )
        return html_path


# ---------------------------------------------------------------------
# APPLICATION LOGGING
# ---------------------------------------------------------------------

def append_application_log(
    evaluation: JobEvaluation,
    job_url: str,
    expected_salary: str,
    cv_path: str,
    cover_letter_path: str,
    status: str,
    notes: str = "",
) -> None:
    """Append one processed job to the application tracking CSV."""

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "timestamp_utc",
        "company_name",
        "role_title",
        "job_url",
        "match_score",
        "work_mode",
        "sponsorship_status",
        "region_code",
        "listed_salary",
        "expected_salary",
        "meets_comp_floor",
        "target_persona",
        "visa_evidence",
        "status",
        "cv_file",
        "cover_letter_file",
        "notes",
    ]

    file_exists = LOG_PATH.exists()

    with LOG_PATH.open(
        "a",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames
        )

        if not file_exists:
            writer.writeheader()

        writer.writerow({
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "company_name": evaluation.company_name,
            "role_title": evaluation.role_title,
            "job_url": normalize_job_url(job_url),
            "match_score": evaluation.match_score,
            "work_mode": evaluation.work_mode,
            "sponsorship_status": evaluation.sponsorship_status,
            "region_code": evaluation.region_code,
            "listed_salary": evaluation.listed_salary_summary,
            "expected_salary": expected_salary,
            "meets_comp_floor": evaluation.meets_comp_floor,
            "target_persona": evaluation.target_persona,
            "visa_evidence": evaluation.visa_evidence,
            "status": status,
            "cv_file": cv_path,
            "cover_letter_file": cover_letter_path,
            "notes": notes,
        })

    rebuild_top_matches_md()


def rebuild_top_matches_md() -> None:
    """Generate a phone-friendly list of all relevant processed jobs."""

    if not LOG_PATH.exists():
        return

    profile = load_profile()
    min_score = get_minimum_match_score(profile)

    rows = []

    with LOG_PATH.open(
        "r",
        encoding="utf-8",
        newline=""
    ) as file:

        for row in csv.DictReader(file):
            try:
                score = int(row.get("match_score") or 0)

                if (
                    score >= min_score
                    and row.get("status") == "TAILORED_READY"
                ):
                    rows.append(row)

            except (TypeError, ValueError):
                continue

    rows.sort(
        key=lambda row: int(row.get("match_score") or 0),
        reverse=True
    )

    lines = [
        "# Relevant Job Matches",
        "",
        f"Minimum configured score: {min_score}",
        "",
        "| Score | Company | Role | Sponsorship | Apply | CV |",
        "|---:|---|---|---|---|---|",
    ]

    for row in rows:
        url = row.get("job_url") or ""
        cv = row.get("cv_file") or ""

        apply_link = (
            f"[Apply]({url})"
            if url.startswith("http")
            else "-"
        )

        cv_link = (
            f"[CV]({cv})"
            if cv
            else "-"
        )

        lines.append(
            f"| {row.get('match_score', '')} "
            f"| {row.get('company_name', '')} "
            f"| {row.get('role_title', '')} "
            f"| {row.get('sponsorship_status', '')} "
            f"| {apply_link} "
            f"| {cv_link} |"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    (OUTPUT_DIR / "top_matches.md").write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )


# ---------------------------------------------------------------------
# SINGLE JOB PROCESSING
# ---------------------------------------------------------------------

def process_single_jd(
    jd_text: str,
    job_url: str = "",
    min_score: int | None = None,
) -> dict | None:
    """Evaluate a job and prepare its tailored application materials."""

    if not os.getenv("GEMINI_API_KEY"):
        raise EnvironmentError(
            "GEMINI_API_KEY is missing. "
            "Configure it as a GitHub Actions secret or environment variable."
        )

    profile = load_profile()

    threshold = get_minimum_match_score(
        profile,
        min_score
    )

    normalized_url = normalize_job_url(job_url)

    if normalized_url and is_duplicate_job(normalized_url):
        print(f"[SKIP] Already processed: {normalized_url}")
        return None

    client = genai.Client()

    print("[STAGE 2] Evaluating job relevance...")

    evaluation = evaluate_job(
        client,
        profile,
        jd_text
    )

    expected_salary = get_expected_salary_string(
        profile,
        evaluation.region_code
    )

    print(
        f"[RESULT] {evaluation.company_name} | "
        f"{evaluation.role_title} | "
        f"Score: {evaluation.match_score}/100"
    )

    print(
        f"[SPONSORSHIP] {evaluation.sponsorship_status}"
    )

    print(
        f"[WORK MODE] {evaluation.work_mode}"
    )

    # Only explicit eligibility restrictions should reject a job.
    if evaluation.work_mode == "REJECT":
        reason = (
            "REJECTED: Explicit eligibility restriction. "
            + evaluation.rationale
        )

        append_application_log(
            evaluation,
            normalized_url,
            expected_salary,
            "",
            "",
            "REJECTED_ELIGIBILITY",
            reason
        )

        print(f"[REJECTED] {reason}")
        return None

    # Salary is informational. It never rejects a job.
    if evaluation.match_score < threshold:
        reason = (
            f"Below configured match threshold ({threshold}). "
            + evaluation.rationale
        )

        append_application_log(
            evaluation,
            normalized_url,
            expected_salary,
            "",
            "",
            "BELOW_MATCH_THRESHOLD",
            reason
        )

        print(f"[SKIPPED] {reason}")
        return None

    print("[STAGE 3] Tailoring CV and cover letter...")

    tailored = tailor_cv_and_cover_letter(
        client,
        profile,
        evaluation,
        jd_text
    )

    cv_path = render_cv_pdf(
        profile,
        tailored,
        evaluation.company_name,
        evaluation.role_title
    )

    stem = build_application_stem(
        evaluation.company_name,
        evaluation.role_title
    )

    cover_letter_path = (
        OUTPUT_DIR / f"{stem}_cover_letter.txt"
    )

    cover_letter_path.write_text(
        tailored.cover_letter,
        encoding="utf-8"
    )

    # No applications are submitted by this script.
    append_application_log(
        evaluation,
        normalized_url,
        expected_salary,
        cv_path.name,
        cover_letter_path.name,
        "TAILORED_READY",
        evaluation.rationale
    )

    print("[READY] Application materials generated.")
    print(f"[CV] {cv_path}")
    print(f"[COVER LETTER] {cover_letter_path}")

    return {
        "evaluation": evaluation,
        "expected_salary": expected_salary,
        "cv_path": cv_path,
        "cover_letter_path": cover_letter_path,
        "job_url": normalized_url,
    }


# ---------------------------------------------------------------------
# COMMAND-LINE ENTRY POINT
# ---------------------------------------------------------------------

def main() -> None:

    parser = argparse.ArgumentParser(
        description=(
            "Stage 2 & 3: Job Evaluation and "
            "Tailored Application Preparation"
        )
    )

    parser.add_argument(
        "--jd-file",
        type=Path,
        help="Path to a plain-text job description."
    )

    parser.add_argument(
        "--job-url",
        type=str,
        default="",
        help="Original job application URL."
    )

    parser.add_argument(
        "--min-score",
        type=int,
        default=None,
        help="Optional override for the profile match threshold."
    )

    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run using the bundled sample job description."
    )

    args = parser.parse_args()

    if args.demo:

        sample_path = (
            BASE_DIR
            / "sample_jds"
            / "sample_eu_role.txt"
        )

        if not sample_path.exists():
            parser.error(
                f"Sample JD not found: {sample_path}"
            )

        jd_text = sample_path.read_text(
            encoding="utf-8"
        )

        job_url = (
            "https://example.com/jobs/sample-demo-role"
        )

    elif args.jd_file:

        if not args.jd_file.exists():
            parser.error(
                f"JD file not found: {args.jd_file}"
            )

        jd_text = args.jd_file.read_text(
            encoding="utf-8"
        )

        job_url = args.job_url

    else:

        parser.error(
            "Provide --jd-file <path> or --demo."
        )

    if not jd_text.strip():
        parser.error("The job description file is empty.")

    result = process_single_jd(
        jd_text,
        job_url=job_url,
        min_score=args.min_score
    )

    if result:
        print("\nApplication package is ready for review.")
        print("No application has been submitted.")


if __name__ == "__main__":
    main()
    

        
