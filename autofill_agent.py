
"""
Deprecated application automation module.

Automatic ATS form filling and application submission have been
disabled. The supported pipeline only discovers jobs, evaluates
relevance and prepares application materials for human review.
"""


def auto_submit_application(*args, **kwargs):
    raise RuntimeError(
        "Automatic application submission is disabled. "
        "Use run_autonomous.py to discover jobs and prepare "
        "application materials for manual review."
    )


def main():
    raise SystemExit(
        "This module is disabled. "
        "Applications must be reviewed and submitted manually."
    )


if __name__ == "__main__":
    main()
