"""
End-to-End Autonomous Job Application Runner (Stages 1 -> 4)
Paced for Gemini Free Tier (<=12 RPM) with automatic 429 retry/backoff.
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


def discover_jobs(profile: dict, results_per_query: int = 8, hours_old: int = 48) -> list[dict]:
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
                    site_name=["indeed", "linkedin"],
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


def evaluate_with_backoff(jd_text: str, job_url: str, min_score: int) -> dict | None:
    """Call Stage 2+3 with automatic retry on Gemini 429 rate limits."""
    for attempt in range(1, 4):
        try:
            return process_single_jd(jd_text, job_url=job_url, min_score=min_score)
        except Exception as err:
            msg = str(err)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                wait_s = 35 * attempt
                print(f"   [RATE LIMIT] Waiting {wait_s}s before retry ({attempt}/3)...")
                time.sleep(wait_s)
            else:
                print(f"   [WARN] Skipping job due to error: {msg[:200]}")
                return None
    print("   [WARN] Rate limit persisted after 3 retries; skipping job.")
    return None


async def run_autonomous(max_submissions: int | None, hours_old: int, visible: bool, max_evaluate: int = 40) -> None:
    profile = load_profile()
    prefs = profile["target_preferences"]
    limit = max_submissions or int(prefs.get("max_auto_submissions_per_run", 10))
    min_score = int(prefs.get("min_match_score", 75))

    seen_urls = load_seen_urls()
    jobs = discover_jobs(profile, hours_old=hours_old)
    print(f"-> Found {len(jobs)} candidate jobs ({len(seen_urls)} already in log).")

    submitted = 0
    evaluated = 0
    for job in jobs:
        if submitted >= limit or evaluated >= max_evaluate:
            print(f"-> Stopping cleanly (submitted={submitted}/{limit}, evaluated={evaluated}/{max_evaluate}).")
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

        evaluated += 1
        pkg = evaluate_with_backoff(jd_text, job_url=url, min_score=min_score)
        time.sleep(5)  # stay safely under 15 RPM on Gemini Free Tier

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
            time.sleep(5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run fully autonomous Stages 1-4 job application pipeline")
    parser.add_argument("--max-submissions", type=int, default=None, help="Max auto-submissions per run.")
    parser.add_argument("--hours-old", type=int, default=48, help="Only scrape jobs posted within N hours.")
    parser.add_argument("--max-evaluate", type=int, default=40, help="Max JDs to evaluate per run.")
    parser.add_argument("--visible", action="store_true", help="Show browser windows instead of headless mode.")
    args = parser.parse_args()

    asyncio.run(run_autonomous(args.max_submissions, args.hours_old, args.visible, args.max_evaluate))


if __name__ == "__main__":
    main()
