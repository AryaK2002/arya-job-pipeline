"""
End-to-End Free Global Autonomous Job Application Runner (Stages 1 -> 4)
Sources: Remotive (Global Remote), Arbeitnow (EU), Indeed (11 countries), LinkedIn.
Includes zero-cost Python pre-filtering + Gemini Free Tier pacing (<=12 RPM) + 429 backoff.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import random
import re
import time
import requests

from autofill_agent import auto_submit_application
from job_pipeline import (
    append_application_log,
    load_profile,
    load_seen_urls,
    process_single_jd,
)

# Zero-cost pre-filter patterns (skip obvious rejects before spending a Gemini API call)
HARD_REJECT_PATTERNS = [
    r"\bno visa sponsorship\b",
    r"\bwithout sponsorship\b",
    r"\bnot able to sponsor\b",
    r"\bcannot sponsor\b",
    r"\bus citizens? only\b",
    r"\bsecurity clearance\b",
    r"\bfluent (norwegian|german|french|dutch|swedish|danish)\b",
    r"\b(7|8|9|10)\+?\s*years? of experience\b",
]
REJECT_TITLE_KEYWORDS = [
    "director", "vp ", "vice president", "principal", "staff ",
    "head of", "engineering manager", "chief ", "hr ", "recruiter", "accountant",
]
KEEP_TITLE_KEYWORDS = [
    "ai", "llm", "copilot", "machine learning", "ml", "software", "backend",
    "full stack", "fullstack", "engineer", "developer", "tpm", "program manager",
    "product manager", "solutions", "governance", "responsible ai", "trust", "safety",
]

COUNTRY_MAP = {
    "india": "India",
    "remote": "USA",
    "united states": "USA",
    "united kingdom": "UK",
    "germany": "Germany",
    "netherlands": "Netherlands",
    "norway": "Norway",
    "ireland": "Ireland",
    "switzerland": "Switzerland",
    "singapore": "Singapore",
    "canada": "Canada",
}


def clean_str(val) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


def passes_free_prefilter(title: str, description: str) -> bool:
    t = title.lower()
    d = description.lower()
    if any(bad in t for bad in REJECT_TITLE_KEYWORDS):
        return False
    if not any(good in t for good in KEEP_TITLE_KEYWORDS):
        return False
    for pat in HARD_REJECT_PATTERNS:
        if re.search(pat, d):
            return False
    return True


def fetch_arbeitnow_jobs() -> list[dict]:
    """Free, no-key API focused on European & visa-sponsored tech jobs."""
    jobs: list[dict] = []
    try:
        resp = requests.get("https://www.arbeitnow.com/api/job-board-api", timeout=20)
        resp.raise_for_status()
        for item in resp.json().get("data", []):
            title = clean_str(item.get("title"))
            desc = strip_html(clean_str(item.get("description")))
            url = clean_str(item.get("url"))
            loc = clean_str(item.get("location"))
            if item.get("remote"):
                loc = f"{loc} (Remote)" if loc else "Remote (EU)"
            if url and desc and passes_free_prefilter(title, desc):
                jobs.append({
                    "job_url": url,
                    "title": title,
                    "company": clean_str(item.get("company_name")),
                    "location": loc or "Europe",
                    "description": desc,
                })
    except Exception as err:
        print(f"   [WARN] Arbeitnow fetch skipped: {err}")
    print(f"-> Arbeitnow matched {len(jobs)} pre-filtered jobs.")
    return jobs


def fetch_remotive_jobs() -> list[dict]:
    """Free, no-key API focused on global remote tech & product jobs."""
    jobs: list[dict] = []
    for category in ("software-dev", "product", "data"):
        try:
            resp = requests.get(
                "https://remotive.com/api/remote-jobs",
                params={"category": category, "limit": 30},
                timeout=20,
            )
            resp.raise_for_status()
            for item in resp.json().get("jobs", []):
                title = clean_str(item.get("title"))
                desc = strip_html(clean_str(item.get("description")))
                url = clean_str(item.get("url"))
                region = clean_str(item.get("candidate_required_location")) or "Worldwide"
                if any(x in region.lower() for x in ("usa only", "us only")):
                    continue
                if url and desc and passes_free_prefilter(title, desc):
                    jobs.append({
                        "job_url": url,
                        "title": title,
                        "company": clean_str(item.get("company_name")),
                        "location": f"Remote ({region})",
                        "description": desc,
                    })
        except Exception as err:
            print(f"   [WARN] Remotive ({category}) skipped: {err}")
    print(f"-> Remotive matched {len(jobs)} pre-filtered jobs.")
    return jobs


def discover_jobs(profile: dict, results_per_query: int = 4, hours_old: int = 72) -> list[dict]:
    """Stage 1: Combine free direct APIs + global Indeed & LinkedIn scraping."""
    discovered: list[dict] = []
    seen_batch: set[str] = set()

    def add_unique(items: list[dict]) -> None:
        for j in items:
            if j["job_url"] and j["job_url"] not in seen_batch:
                seen_batch.add(j["job_url"])
                discovered.append(j)

    add_unique(fetch_remotive_jobs())
    add_unique(fetch_arbeitnow_jobs())

    try:
        from jobspy import scrape_jobs  # type: ignore
    except ImportError:
        random.shuffle(discovered)
        return discovered

    prefs = profile["target_preferences"]
    for query in prefs["search_queries"]:
        for location in prefs["search_locations"]:
            country = COUNTRY_MAP.get(location.lower(), "India")
            print(f"-> Scraping '{query}' in '{location}' (country={country})...")
            try:
                df = scrape_jobs(
                    site_name=["indeed", "linkedin"],
                    search_term=query,
                    location=location,
                    country_indeed=country,
                    results_wanted=results_per_query,
                    hours_old=hours_old,
                    linkedin_fetch_description=True,
                )
            except Exception as err:
                print(f"   [WARN] Scrape skipped for ({query}, {location}): {err}")
                continue

            for _, row in df.iterrows():
                url = clean_str(row.get("job_url_direct")) or clean_str(row.get("job_url"))
                desc = clean_str(row.get("description"))
                title = clean_str(row.get("title"))
                if not url or not desc or url in seen_batch:
                    continue
                if not passes_free_prefilter(title, desc):
                    continue
                seen_batch.add(url)
                discovered.append({
                    "job_url": url,
                    "title": title,
                    "company": clean_str(row.get("company")),
                    "location": clean_str(row.get("location")) or location,
                    "description": desc,
                })

    # Mix regions evenly so one country doesn't consume all evaluation slots
    random.shuffle(discovered)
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
    return None


async def run_autonomous(max_submissions: int | None, hours_old: int, visible: bool, max_evaluate: int = 50, min_score: int = 65) -> None:
    profile = load_profile()
    prefs = profile["target_preferences"]
    limit = max_submissions or int(prefs.get("max_auto_submissions_per_run", 10))

    seen_urls = load_seen_urls()
    jobs = discover_jobs(profile, hours_old=hours_old)
    print(f"-> Found {len(jobs)} pre-filtered candidate jobs ({len(seen_urls)} already in log).")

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
    parser = argparse.ArgumentParser(description="Run free global autonomous Stages 1-4 job application pipeline")
    parser.add_argument("--max-submissions", type=int, default=None, help="Max auto-submissions per run.")
    parser.add_argument("--hours-old", type=int, default=72, help="Only scrape jobs posted within N hours.")
    parser.add_argument("--max-evaluate", type=int, default=50, help="Max JDs to evaluate per run.")
    parser.add_argument("--min-score", type=int, default=65, help="Minimum fit score (default: 65).")
    parser.add_argument("--visible", action="store_true", help="Show browser windows instead of headless mode.")
    args = parser.parse_args()

    asyncio.run(run_autonomous(args.max_submissions, args.hours_old, args.visible, args.max_evaluate, args.min_score))


if __name__ == "__main__":
    main()
