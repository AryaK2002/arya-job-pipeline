
"""
Global Job Discovery Runner — Stages 1 to 3

Stage 1: Discover jobs from Remotive, Arbeitnow and Indeed.
Stage 2: Evaluate job fit, location, sponsorship and salary with Gemini.
Stage 3: Prepare tailored CVs and cover letters.

Safety:
- No automatic application submission.
- No automatic ATS form filling.
- No CAPTCHA or anti-bot bypass.
- Salary is informational, not an automatic rejection criterion.
- Sponsorship uncertainty is preserved for review.
- LinkedIn scraping is opt-in because of observed rate limits.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
import argparse
import html
import json
import os
import re
import time
import requests

from job_pipeline import (
    get_minimum_match_score,
    load_profile,
    load_seen_urls,
    normalize_job_url,
    process_single_jd,
)

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

COUNTRY_MAP = {
    "india": "India",

    "united states": "USA",
    "usa": "USA",
    "us": "USA",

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

    # Additional European target countries
    "france": "France",
    "sweden": "Sweden",
    "denmark": "Denmark",
    "finland": "Finland",
    "poland": "Poland",
    "spain": "Spain",
    "portugal": "Portugal",
    "czechia": "Czech Republic",
    "czech republic": "Czech Republic",
}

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
    "Customer Success Engineer",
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
]


def clean_str(value) -> str:
    if value is None:
        return ""

    result = str(value).strip()

    if result.lower() in ("nan", "none", "null"):
        return ""

    return result


def strip_html(value: str) -> str:
    """Convert HTML job descriptions into readable plain text."""

    value = html.unescape(clean_str(value))

    value = re.sub(
        r"<(script|style).*?</\1>",
        " ",
        value,
        flags=re.IGNORECASE | re.DOTALL,
    )

    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)

    return value.strip()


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

    if not url.startswith(("http://", "https://")):
        return None

    return {
        "job_url": url,
        "title": title,
        "company": clean_str(company),
        "location": clean_str(location),
        "description": description,
    }


def fetch_arbeitnow_jobs() -> list[dict]:
    """Fetch publicly available jobs from Arbeitnow."""

    jobs = []

    try:
        response = requests.get(
            "https://www.arbeitnow.com/api/job-board-api",
            timeout=25,
            headers={"User-Agent": "AryaJobDiscovery/1.0"},
        )
        response.raise_for_status()

        for item in response.json().get("data", []):

            location = clean_str(item.get("location"))

            if item.get("remote"):
                location = (
                    f"{location} (Remote)"
                    if location
                    else "Remote"
                )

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
    """Fetch remote jobs from Remotive."""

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
                headers={"User-Agent": "AryaJobDiscovery/1.0"},
            )

            response.raise_for_status()

            for item in response.json().get("jobs", []):

                location = (
                    clean_str(
                        item.get("candidate_required_location")
                    )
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
                f"[WARN] Remotive category {category} unavailable: "
                f"{error}"
            )

    print(f"[DISCOVERY] Remotive: {len(jobs)} jobs")
    return jobs


def discover_jobs(
    profile: dict,
    results_per_query: int = 10,
    hours_old: int = 168,
    max_searches: int = 20,
    include_linkedin: bool = False,
) -> list[dict]:
    """
    Discover jobs from public job APIs and JobSpy.

    JobSpy searches are deliberately bounded and rotated daily.
    LinkedIn is excluded by default due to observed 429 blocks.
    """

    discovered = []
    seen = set()

    def add_jobs(items):

        for job in items:

            url = normalize_job_url(
                job.get("job_url", "")
            )

            if not url or url in seen:
                continue

            seen.add(url)
            job["job_url"] = url
            discovered.append(job)

    # Public job-board APIs.
    add_jobs(fetch_remotive_jobs())
    add_jobs(fetch_arbeitnow_jobs())

    try:
        from jobspy import scrape_jobs
    except ImportError:
        print(
            "[WARN] python-jobspy is unavailable. "
            "Continuing with direct job APIs."
        )
        return discovered

    preferences = profile.get("target_preferences", {})

    configured_queries = preferences.get(
        "search_queries",
        [],
    )

    queries = list(dict.fromkeys(
        configured_queries + DEFAULT_SEARCH_QUERIES
    ))

    locations = preferences.get(
        "search_locations",
        [
            "India",
            "United States",
            "United Kingdom",
            "Germany",
            "Netherlands",
            "Norway",
            "Ireland",
            "Switzerland",
            "Singapore",
            "Canada",
            "Australia",
        ],
    )

    # Build supported query/location combinations.
    pairs = []

    for location in locations:

        country = COUNTRY_MAP.get(
            str(location).strip().lower()
        )

        if not country:
            print(
                f"[INFO] Direct API sources will cover "
                f"remote/unsupported location: {location}"
            )
            continue

        for query in queries:
            pairs.append((query, location, country))

    if not pairs:
        print("[INFO] No supported JobSpy search combinations.")
        return discovered

    # Rotate the starting point each UTC day so that a large
    # search matrix is covered gradually without hundreds of
    # requests in one workflow execution.
    day_number = datetime.now(
        timezone.utc
    ).timetuple().tm_yday

    start = (day_number * max_searches) % len(pairs)

    selected_pairs = [
        pairs[(start + index) % len(pairs)]
        for index in range(min(max_searches, len(pairs)))
    ]

    sites = ["indeed"]

    if include_linkedin:
        sites.append("linkedin")

    print(
        f"[DISCOVERY] JobSpy searches selected: "
        f"{len(selected_pairs)} / {len(pairs)}"
    )

    print(
        f"[DISCOVERY] JobSpy sources: {', '.join(sites)}"
    )

    for index, (query, location, country) in enumerate(
        selected_pairs,
        start=1,
    ):

        print(
            f"[SEARCH {index}/{len(selected_pairs)}] "
            f"{query} | {location}"
        )

        try:
            dataframe = scrape_jobs(
                site_name=sites,
                search_term=query,
                location=location,
                country_indeed=country,
                results_wanted=results_per_query,
                hours_old=hours_old,
                fetch_description=True,
            )

        except Exception as error:

            message = str(error)
            print(
                f"[WARN] Search failed for {query} / "
                f"{location}: {message[:250]}"
            )

            # Do not continue hammering a source after it blocks us.
            if (
                "429" in message
                or "blocked" in message.lower()
                or "rate limit" in message.lower()
            ):
                print(
                    "[STOP] Job-board rate limit detected. "
                    "Stopping JobSpy searches for this run."
                )
                break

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
                strip_html(row.get("description", "")),
            )

            if job:
                add_jobs([job])

    print(
        f"\n[DISCOVERY COMPLETE] "
        f"{len(discovered)} unique jobs found."
    )

    return discovered


def save_discovered_jobs(jobs: list[dict]) -> Path:
    """Save newly discovered jobs for inspection."""

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    path = OUTPUT_DIR / "discovered_jobs.json"

    path.write_text(
        json.dumps(
            jobs,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return path


def evaluate_with_backoff(
    jd_text: str,
    job_url: str,
    min_score: int,
):
    """Retry transient Gemini rate limits without submitting anything."""

    for attempt in range(1, 4):

        try:
            return process_single_jd(
                jd_text,
                job_url=job_url,
                min_score=min_score,
            )

        except Exception as error:

            message = str(error)

            rate_limited = (
                "429" in message
                or "RESOURCE_EXHAUSTED" in message
                or "quota" in message.lower()
            )

            if rate_limited and attempt < 3:

                wait_seconds = 30 * attempt

                print(
                    f"[GEMINI RATE LIMIT] "
                    f"Waiting {wait_seconds}s "
                    f"(attempt {attempt}/3)."
                )

                time.sleep(wait_seconds)
                continue

            print(
                f"[ERROR] Evaluation failed: "
                f"{message[:350]}"
            )

            return None

    return None



def run_pipeline(
    hours_old: int = 168,
    max_evaluate: int = 25,
    min_score: int | None = None,
    results_per_query: int = 10,
    max_searches: int = 20,
    include_linkedin: bool = False,
):
    """Discover, evaluate and prepare application materials."""
    if not os.getenv("GEMINI_API_KEY"):
        raise EnvironmentError(
            "GEMINI_API_KEY is missing. Add it as a GitHub Actions secret."
        )

    if max_evaluate < 1:
        raise ValueError("--max-evaluate must be at least 1.")

    if max_searches < 1:
        raise ValueError("--max-searches must be at least 1.")

    if results_per_query < 1:
        raise ValueError("--results-per-query must be at least 1.")

    if hours_old < 1:
        raise ValueError("--hours-old must be at least 1.")

    profile = load_profile()

    threshold = get_minimum_match_score(
        profile,
        min_score,
    )

    print("=" * 65)
    print("GLOBAL JOB DISCOVERY AND CV PREPARATION")
    print("=" * 65)

    print(f"[CONFIG] Minimum match score: {threshold}")
    print(f"[CONFIG] Maximum AI evaluations: {max_evaluate}")
    print(f"[CONFIG] Maximum JobSpy searches: {max_searches}")
    print(f"[CONFIG] Results per search: {results_per_query}")
    print(f"[CONFIG] Job age window: {hours_old} hours")

    print("[SAFETY] Automatic application submission: DISABLED")
    print("[SAFETY] Automatic form filling: DISABLED")

    previously_seen = load_seen_urls()

    jobs = discover_jobs(
        profile,
        results_per_query=results_per_query,
        hours_old=hours_old,
        max_searches=max_searches,
        include_linkedin=include_linkedin,
    )

    new_jobs = [
        job
        for job in jobs
        if normalize_job_url(job["job_url"])
        not in previously_seen
    ]

    print(f"\n[RESULTS] Total discovered: {len(jobs)}")
    print(
        f"[RESULTS] Previously processed: "
        f"{len(jobs) - len(new_jobs)}"
    )
    print(f"[RESULTS] New jobs: {len(new_jobs)}")

    discovery_file = save_discovered_jobs(new_jobs)

    print(f"[SAVED] Discovery list: {discovery_file}")

    evaluated = 0
    prepared = 0

    for job in new_jobs:

        if evaluated >= max_evaluate:
            print("[STOP] Maximum AI evaluation limit reached.")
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
            f"[EVALUATING {evaluated}/"
            f"{min(len(new_jobs), max_evaluate)}] "
            f"{job['title']} | {job['company']}"
        )

        package = evaluate_with_backoff(
            jd_text,
            job_url=url,
            min_score=threshold,
        )

        if not package:
            continue

        prepared += 1

        evaluation = package["evaluation"]

        print(
            f"[PREPARED] {evaluation.company_name} — "
            f"{evaluation.role_title}"
        )

        print(f"[SCORE] {evaluation.match_score}/100")
        print(
            f"[SPONSORSHIP] "
            f"{evaluation.sponsorship_status}"
        )
        print(f"[WORK MODE] {evaluation.work_mode}")
        print(f"[CV] {package['cv_path']}")
        print(
            f"[COVER LETTER] "
            f"{package['cover_letter_path']}"
        )

        # process_single_jd writes the TAILORED_READY row.
        # Do not append a duplicate row here.

        # Gentle pacing between Gemini requests.
        if evaluated < min(len(new_jobs), max_evaluate):
            time.sleep(6)

    print("\n" + "=" * 65)
    print("PIPELINE FINISHED")
    print("=" * 65)

    print(f"Jobs discovered: {len(jobs)}")
    print(f"Jobs evaluated: {evaluated}")
    print(f"Application packages prepared: {prepared}")
    print("Applications submitted: 0")
    print(f"Review files in: {OUTPUT_DIR}")


def main():

    parser = argparse.ArgumentParser(
        description=(
            "Global job discovery, relevance evaluation "
            "and tailored CV preparation."
        )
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
        default=25,
        help="Maximum number of jobs to evaluate with Gemini.",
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
        default=10,
        help="Maximum results requested per JobSpy search.",
    )

    parser.add_argument(
        "--max-searches",
        type=int,
        default=20,
        help="Maximum JobSpy query/location searches per run.",
    )

    parser.add_argument(
        "--include-linkedin",
        action="store_true",
        help=(
            "Also query LinkedIn through JobSpy. "
            "May receive 429 rate limits; disabled by default."
        ),
    )

    args = parser.parse_args()

    run_pipeline(
        hours_old=args.hours_old,
        max_evaluate=args.max_evaluate,
        min_score=args.min_score,
        results_per_query=args.results_per_query,
        max_searches=args.max_searches,
        include_linkedin=args.include_linkedin,
    )


if __name__ == "__main__":
    main()
    
