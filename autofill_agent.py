"""
Stage 4: Fully Automated ATS Form Submission (Browser Use + Gemini)
Navigates to the ATS URL, uploads the tailored PDF, enters COL-adjusted salary
expectations and hardcoded visa rules, and clicks Submit automatically without manual pause.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROFILE_PATH = BASE_DIR / "master_profile.json"


def build_autonomous_task(
    profile: dict,
    job_url: str,
    cv_pdf_path: Path,
    cover_letter_text: str,
    expected_salary: str,
) -> str:
    p = profile["personal"]
    auth = profile["work_authorization_guardrails"]
    rules_block = "\n".join(f"- {r}" for r in auth["hard_rules"])

    fields = [
        f"- Full Name: {p['full_name']}",
        f"- Email: {p['email']}",
        f"- Phone: {p['phone']}",
        f"- Current Location: {p['location']}",
    ]
    if p.get("linkedin"):
        fields.append(f"- LinkedIn: {p['linkedin']}")
    if p.get("github"):
        fields.append(f"- GitHub: {p['github']}")
    fields.append(f"- Expected Compensation (COL-adjusted for this region): {expected_salary}")
    fields.append(f"- Resume/CV file to upload: {cv_pdf_path.resolve()}")
    fields_block = "\n".join(fields)

    return f"""
Navigate to: {job_url}

Complete and SUBMIT the job application for {p['full_name']} autonomously using ONLY these verified details:
{fields_block}

Cover letter / motivation note (if requested):
\"\"\"{cover_letter_text}\"\"\"

CRITICAL WORK-AUTHORIZATION GUARDRAILS (NEVER VIOLATE):
{rules_block}

AUTONOMOUS SUBMISSION INSTRUCTIONS:
1. Fill all required fields accurately. For salary expectation fields, enter the numeric midpoint from '{expected_salary}' matching the form's requested currency/unit.
2. Upload the tailored PDF resume from {cv_pdf_path.resolve()}.
3. Answer short open-ended questions concisely using Arya's verified Microsoft Dynamics 365 Supervisor AI, AI guardrails, and Jadavpur University background.
4. Click the final Submit / Apply button and wait for the confirmation screen.
5. Return a brief status summary starting with either:
   - "SUBMITTED: <confirmation message>" if the application succeeded, OR
   - "BLOCKED: <reason>" ONLY if a CAPTCHA, mandatory account login/2FA, or broken form prevents submission.
"""


async def auto_submit_application(
    job_url: str,
    cv_pdf: Path,
    cover_letter_file: Path | None,
    expected_salary: str,
    headless: bool = True,
) -> tuple[str, str]:
    """Run fully automated ATS submission. Returns (status, summary_message)."""
    if not os.getenv("GEMINI_API_KEY"):
        raise EnvironmentError("Set GEMINI_API_KEY in your environment before running autofill.")

    try:
        from browser_use import Agent, Browser, ChatGoogle  # type: ignore
    except ImportError as exc:
        raise ImportError(
            "Install browser-use and Playwright first: pip install browser-use playwright && playwright install chromium"
        ) from exc

    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    cover_letter_text = (
        cover_letter_file.read_text(encoding="utf-8")
        if cover_letter_file and cover_letter_file.exists()
        else ""
    )

    task_prompt = build_autonomous_task(profile, job_url, cv_pdf, cover_letter_text, expected_salary)
    browser = Browser("chromium", headless=headless)
    llm = ChatGoogle(model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))

    agent = Agent(
        task=task_prompt,
        llm=llm,
        browser=browser,
    )
    history = await agent.run()
    final_val = history.final_result() if hasattr(history, "final_result") else history
    final_text = str(final_val or "").strip()


    if final_text.upper().startswith("SUBMITTED"):
        return "SUBMITTED", final_text
    if final_text.upper().startswith("BLOCKED"):
        return "BLOCKED_CAPTCHA_OR_LOGIN", final_text
    return "COMPLETED_UNCONFIRMED", final_text or "Agent finished without explicit confirmation string."


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 4 Fully Automated ATS Submission")
    parser.add_argument("--job-url", required=True, help="Direct ATS application URL.")
    parser.add_argument("--cv-pdf", type=Path, required=True, help="Path to tailored Arya_Kanta_<Company>.pdf.")
    parser.add_argument("--cover-letter", type=Path, default=None, help="Optional path to cover letter .txt.")
    parser.add_argument("--expected-salary", required=True, help="COL-adjusted expected salary string.")
    parser.add_argument("--visible", action="store_true", help="Show the browser window instead of headless mode.")
    args = parser.parse_args()

    status, summary = asyncio.run(
        auto_submit_application(
            job_url=args.job_url,
            cv_pdf=args.cv_pdf,
            cover_letter_file=args.cover_letter,
            expected_salary=args.expected_salary,
            headless=not args.visible,
        )
    )
    print(f"[{status}] {summary}")


if __name__ == "__main__":
    main()
