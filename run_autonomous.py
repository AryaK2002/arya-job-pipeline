"""
End-to-End Autonomous Job Application Runner (Stages 1 -> 4)
1. Scrapes fresh roles via python-jobspy across configured queries & locations (deduplicated).
2. Evaluates visa eligibility, role fit (>=75), and COL-adjusted compensation (30-35 LPA India baseline).
3. Generates a tailored 1-page PDF CV + 150-word cover letter.
4. Automatically fills and submits the ATS form headlessly with zero manual review.
"""

from __future__ import annotations

import argparse
import asyncio
import time

from autofill_agent import auto_submit_application
from job_pipeline import (
    append_application_log,
    load_profile,
    load_seen_urls,
    process_single_jd,
)


def discover_jobs(profile: dict, results_per_query: int = 10, hours_old: int = 48) -> list[dict]:
    """Stage 1: Discover recent job listings via python-jobspy."""
    try:
        from jobspy import scrape_jobs  # type: ignore
    except ImportError as exc:
        raise ImportError("Install python-jobspy first: pip install python-jobspy") from exc

    prefs = profile["target_preferences"]
    discovered: list[dict] = []
    seen_batch: set[str] = set()

    for query in prefs["search_queries"]:
        for location in prefs["search_locations"]:
            print(f"-> Scraping '{query}' in '{location}'...")
            try:
                df = scrape_jobs(
                    site_name=["indeed", "linkedin", "glassdoor"],
                    search_term=query,
                    location=location,
                    results_wanted=results_per_query,
                    hours_old=hours_old,
                    linkedin_fetch_description=True,
                )
            except Exception as err:
                print(f"   [WARN] Scrape skipped for ({query}, {location}): {err}")
                continue

            for _, row in df.iterrows():
                url = str(row.get("job_url_direct") or row.get("job_url") or "").strip()
                desc = str(row.get("description") or "").strip()
                if not url or not desc or url in seen_batch:
                    continue
                seen_batch.add(url)
                discovered.append(
                    {
                        "job_url": url,
                        "title": str(row.get("title") or ""),
                        "company": str(row.get("company") or ""),
                        "location": str(row.get("location") or location),
                        "description": desc,
                    }
                )
    return discovered


async def run_autonomous(max_submissions: int | None, hours_old: int, visible: bool) -> None:
    profile = load_profile()
    prefs = profile["target_preferences"]
    limit = max_submissions or int(prefs.get("max_auto_submissions_per_run", 10))
    min_score = int(prefs.get("min_match_score", 75))

    seen_urls = load_seen_urls()
    jobs = discover_jobs(profile, hours_old=hours_old)
    print(f"-> Found {len(jobs)} candidate jobs ({len(seen_urls)} already in log).")

    submitted = 0
    for job in jobs:
        if submitted >= limit:
            print(f"-> Reached per-run submission cap ({limit}). Stopping cleanly.")
            break

        url = job["job_url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)

        jd_text = (
            f"Company: {job['company']}\n"
            f"Title: {job['title']}\n"
            f"Location: {job['location']}\n\n"
            f"{job['description']}"
        )

        pkg = process_single_jd(jd_text, job_url=url, min_score=min_score)
        if not pkg:
            continue

        print(f"-> Auto-submitting: {pkg['evaluation'].company_name} — {pkg['evaluation'].role_title}")
        try:
            status, summary = await auto_submit_application(
                job_url=url,
                cv_pdf=pkg["cv_path"],
                cover_letter_file=pkg["cover_letter_path"],
                expected_salary=pkg["expected_salary"],
                headless=not visible,
            )
        except Exception as err:
            status, summary = "ERROR_AUTOFILL", str(err)

        append_application_log(
            pkg["evaluation"],
            url,
            pkg["expected_salary"],
            pkg["cv_path"].name,
            pkg["cover_letter_path"].name,
            status,
            summary,
        )
        print(f"   [{status}] {summary}")
        if status == "SUBMITTED":
            submitted += 1
            time.sleep(5)  # brief pacing between submissions


def main() -> None:
    parser = argparse.ArgumentParser(description="Run fully autonomous Stages 1-4 job application pipeline")
    parser.add_argument("--max-submissions", type=int, default=None, help="Max auto-submissions per run (default from profile: 10).")
    parser.add_argument("--hours-old", type=int, default=48, help="Only scrape jobs posted within N hours (default: 48).")
    parser.add_argument("--visible", action="store_true", help="Show browser windows instead of headless mode.")
    args = parser.parse_args()

    asyncio.run(run_autonomous(args.max_submissions, args.hours_old, args.visible))


if __name__ == "__main__":
    main()
