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


def fetch
