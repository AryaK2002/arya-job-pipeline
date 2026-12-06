
"""
Global Job Discovery Runner — Stages 1 to 3

Stage 1: Discover jobs from Remotive, Arbeitnow, Indeed and LinkedIn.
Stage 2: Evaluate relevance, sponsorship and salary using Gemini.
Stage 3: Generate tailored CVs and cover letters.

Safety:
- No automatic applications.
- No automatic form filling.
- No salary-based rejection.
- Sponsorship uncertainty is preserved for review.
- Broad job discovery with no restrictive title or experience pre-filter.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import requests

from job_pipeline import (
    load_profile,
    load_seen_urls,
    process_single_jd,
    get_minimum_match_score,
    normalize_job_url,
)

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

COUNTRY_MAP = {
    "india": "India",
    "united states": "USA",
    "united kingdom": "UK",
    "uk": "UK",
    "germany": "Germany",
    "netherlands": "Netherlands",
    "norway": "Norway",
    "ireland": "Ireland",
    "switzerland": "Switzerland",
    "singapore": "Singapore",
    "canada": "Canada",
    "australia": "Australia",
}

# Broader queries supplement the profile's configured queries.
DEFAULT_SEARCH_QUERIES = [
    "Technical Program Manager",
    "Technical Project Manager",
    "Program Manager technology",
    "Associate Product Manager",
    "Technical Product Manager",
    "Product Operations",
    "Product Analyst",
    "Solutions Engineer",
    "Solutions Consultant",
    "Customer Engineer",
    "Customer Success Engineer technical",
    "Implementation Engineer",
    "Deployment Engineer",
    "Technical Consultant",
    "Professional Services Engineer",
    "AI Governance",
    "Responsible AI",
    "AI Risk",
    "Trust and Safety AI",
    "Software Engineer",
    "Full Stack Engineer",
    "Backend Engineer",
    "Applied AI Engineer",
    "AI Engineer",
]


def clean_str(value) -> str:
    if value is None:
        return ""

    result = str(value).strip()

    if result.lower() in ("nan", "none", "null"):
        return ""

    return result


def strip_html(text: str) -> str:
    text = re.sub(
        r"<(script|style).*?</\1>",
        " ",
        text or "",
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def make_job(
    url: str,
    title: str,
    company: str,
    location: str,
    description: str,
) -> dict | None:

    url = normalize_job_url(url)
    title = clean_str(title)
    description = clean_str(description)

    if not url or not title or not description:
        return None

    return {
        "job_url": url,
        "title": title,
        "company": clean_str(company),
        "location": clean_str(location),
        "description": description,
    }


def fetch_arbeitnow_jobs() -> list[dict]:
    """Fetch European jobs from Arbeitnow."""

    jobs = []

    try:
        response = requests.get(
            "https://www.arbeitnow.com/api/job-board-api",
            timeout=25,
        )
        response.raise_for_status()

        for item in response.json().get("data", []):

            location = clean_str(item.get("location"))

            if item.get("remote"):
                location = f"{location} (Remote)" if location else "Remote"

            job = make_job(
                item.get("url", ""),
                item.get("title", ""),
                item.get("company_name", ""),
                location or "Europe",
                strip_html(item.get("description", "")),
            )

            if job:
                jobs.append(job)

    except Exception as error:
        print(f"[WARN] Arbeitnow unavailable: {error}")

    print(f"[DISCOVERY] Arbeitnow: {len(jobs)} jobs")
    return jobs


def fetch_remotive_jobs() -> list[dict]:
    """Fetch global remote jobs across multiple categories."""

    jobs = []

    categories = [
        "software-dev",
        "product",
        "data",
        "customer-support",
        "all-others",
    ]

    for category in categories:

        try:
            response = requests.get(
                "https://remotive.com/api/remote-jobs",
                params={
                    "category": category,
                    "limit": 100,
                },
                timeout=25,
            )
            response.raise_for_status()

            for item in response.json().get("jobs", []):

                location = (
                    clean_str(item.get("candidate_required_location"))
                    or "Worldwide"
                )

                job = make_job(
                    item.get("url", ""),
                    item.get("title", ""),
                    item.get("company_name", ""),
                    f"Remote ({location})",
                    strip_html(item.get("description", "")),
                )

                if job:
                    jobs.append(job)

        except Exception as error:
            print(
                f"[WARN] Remotive category {category} unavailable: {error}"
            )

    print(f"[DISCOVERY] Remotive: {len(jobs)} jobs")
    return jobs


def discover_jobs(
    profile: dict,
    results_per_query: int = 15,
    hours_old: int = 168,
) -> list[dict]:
    """
    Stage 1: Discover broadly.

    Do not reject jobs based on title, years of experience,
    preferred qualifications, salary or unmentioned sponsorship.
    Gemini performs the detailed evaluation later.
    """

    discovered = []
    seen = set()

    def add_jobs(items):

        for job in items:

            url = normalize_job_url(job.get("job_url", ""))

            if not url or url in seen:
                continue

            seen.add(url)
            job["job_url"] = url
            discovered.append(job)

    add_jobs(fetch_remotive_jobs())
    add_jobs(fetch_arbeitnow_jobs())

    try:
        from jobspy import scrape_jobs
    except ImportError:
        print(
            "[WARN] python-jobspy is not installed. "
            "Using direct job APIs only."
        )
        return discovered

    preferences = profile.get("target_preferences", {})

    configured_queries = preferences.get("search_queries", [])

    queries = list(dict.fromkeys(
        configured_queries + DEFAULT_SEARCH_QUERIES
    ))

    locations = preferences.get(
        "search_locations",
        ["India", "United States", "United Kingdom", "Germany",
         "Netherlands", "Norway", "Ireland", "Switzerland",
         "Singapore", "Canada", "Australia"],
    )

    for location in locations:

        country = COUNTRY_MAP.get(location.lower())

        if not country:
            print(
                f"[INFO] Skipping unsupported JobSpy location: {location}"
            )
            continue

        for query in queries:

            print(
                f"[SEARCH] {query} | {location}"
            )

            try:
                dataframe = scrape_jobs(
                    site_name=["indeed", "linkedin"],
                    search_term=query,
                    location=location,
                    country_indeed=country,
                    results_wanted=results_per_query,
                    hours_old=hours_old,
                    fetch_description=True,
                )

            except Exception as error:
                print(
                    f"[WARN] Search failed for "
                    f"{query} / {location}: {error}"
                )
                continue

            if dataframe is None or dataframe.empty:
                continue

            for _, row in dataframe.iterrows():

                url = (
                    clean_str(row.get("job_url_direct"))
                    or clean_str(row.get("job_url"))
                )

                job = make_job(
                    url,
                    row.get("title", ""),
                    row.get("company", ""),
                    row.get("location", "") or location,
                    row.get("description", ""),
                )

                if job:
                    add_jobs([job])

    # Preserve discovery order; do not randomly shuffle results.
    print(f"\n[DISCOVERY COMPLETE] {len(discovered)} unique jobs found.")

    return discovered


def save_discovered_jobs(jobs: list[dict]) -> Path:
    """Save the discovery results for inspection."""

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    path = OUTPUT_DIR / "discovered_jobs.json"

    path.write_text(
        json.dumps(jobs, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return path


def evaluate_with_backoff(
    jd_text: str,
    job_url: str,
    min_score: int,
):
    """Evaluate a job with retries for Gemini rate limits."""

    for attempt in range(1, 5):

        try:
            return process_single_jd(
                jd_text,
                job_url=job_url,
                min_score=min_score,
            )

        except Exception as error:

            message = str(error)

            if (
                "429" in message
                or "RESOURCE_EXHAUSTED" in message
            ):
                wait_seconds = 30 * attempt

                print(
                    f"[RATE LIMIT] Waiting {wait_seconds}s "
                    f"(attempt {attempt}/4)"
                )

                time.sleep(wait_seconds)
                continue

            print(f"[ERROR] Job evaluation failed: {message[:300]}")
            return None

    print("[ERROR] Gemini retry limit reached.")
    return None


async def run_pipeline(
    hours_old: int = 168,
    max_evaluate: int = 100,
    min_score: int | None = None,
    results_per_query: int = 15,
):
    """Discover, evaluate and prepare applications. Never submit them."""

    profile = load_profile()

    threshold = get_minimum_match_score(
        profile,
        min_score,
    )

    print("=" * 65)
    print("GLOBAL JOB DISCOVERY AND CV TAILORING PIPELINE")
    print("=" * 65)

    print(f"[CONFIG] Minimum match score: {threshold}")
    print(f"[CONFIG] Maximum evaluations: {max_evaluate}")
    print(f"[CONFIG] Job age window: {hours_old} hours")
    print("[SAFETY] Automatic application submission is DISABLED.")

    previously_seen = load_seen_urls()

    jobs = discover_jobs(
        profile,
        results_per_query=results_per_query,
        hours_old=hours_old,
    )

    new_jobs = [
        job for job in jobs
        if normalize_job_url(job["job_url"]) not in previously_seen
    ]

    print(f"\n[RESULTS] Total discovered: {len(jobs)}")
    print(f"[RESULTS] Previously processed: {len(jobs) - len(new_jobs)}")
    print(f"[RESULTS] New jobs: {len(new_jobs)}")

    discovery_file = save_discovered_jobs(new_jobs)

    print(f"[SAVED] Discovery list: {discovery_file}")

    evaluated = 0
    prepared = 0

    for job in new_jobs:

        if evaluated >= max_evaluate:
            print("[STOP] Maximum evaluation limit reached.")
            break

        url = job["job_url"]

        jd_text = (
            f"Company: {job['company']}\n"
            f"Title: {job['title']}\n"
            f"Location: {job['location']}\n"
            f"Job URL: {url}\n\n"
            f"{job['description']}"
        )

        evaluated += 1

        print("\n" + "-" * 65)
        print(
            f"[EVALUATING {evaluated}/{min(len(new_jobs), max_evaluate)}] "
            f"{job['title']} | {job['company']}"
        )

        package = evaluate_with_backoff(
            jd_text,
            job_url=url,
            min_score=threshold,
        )

        # Gemini free-tier pacing.
        time.sleep(6)

        if not package:
            continue

        prepared += 1

        evaluation = package["evaluation"]

        print(
            f"[PREPARED] {evaluation.company_name} — "
            f"{evaluation.role_title}"
        )

        print(f"[SCORE] {evaluation.match_score}/100")
        print(f"[SPONSORSHIP] {evaluation.sponsorship_status}")
        print(f"[WORK MODE] {evaluation.work_mode}")
        print(f"[CV] {package['cv_path']}")
        print(f"[COVER LETTER] {package['cover_letter_path']}")

        # process_single_jd already records TAILORED_READY.
        # Do not append another CSV row here.

    print("\n" + "=" * 65)
    print("PIPELINE FINISHED")
    print("=" * 65)

    print(f"Jobs discovered: {len(jobs)}")
    print(f"Jobs evaluated: {evaluated}")
    print(f"Application packages prepared: {prepared}")
    print("Applications submitted: 0")
    print(f"Review your files in: {OUTPUT_DIR}")


def main():

    parser = argparse.ArgumentParser(
        description="Global job discovery and CV preparation."
    )

    parser.add_argument(
        "--hours-old",
        type=int,
        default=168,
        help="Search jobs posted within this many hours.",
    )

    parser.add_argument(
        "--max-evaluate",
        type=int,
        default=100,
        help="Maximum number of jobs to evaluate.",
    )

    parser.add_argument(
        "--min-score",
        type=int,
        default=None,
        help="Optional override of the profile match threshold.",
    )

    parser.add_argument(
        "--results-per-query",
        type=int,
        default=15,
        help="Results requested per search query and location.",
    )

    args = parser.parse_args()

    asyncio.run(
        run_pipeline(
            hours_old=args.hours_old,
            max_evaluate=args.max_evaluate,
            min_score=args.min_score,
            results_per_query=args.results_per_query,
        )
    )


if __name__ == "__main__":
    main()
                    
