from __future__ import annotations

from pathlib import Path

from .config import Preferences


def output_paths(preferences: Preferences) -> dict[str, Path]:
    directory = preferences.outputs.output_dir()
    return {
        "dir": directory,
        "raw": directory / preferences.outputs.raw_file,
        "headhunter_shortlist": directory / preferences.outputs.headhunter_shortlist_file,
        "lp_store": directory / "linkedin_posts.json",
        "lp_decisions": directory / "linkedin_posts_decisions.jsonl",
        "lp_review": directory / "linkedin_posts_review.md",
        "lp_exchange": directory / "linkedin_posts_cases.jsonl",
        "lp_schema": directory / "linkedin_posts_schema.json",
        "lp_instructions": directory / "linkedin_posts_instructions.txt",
        "lp_shortlist": directory / "shortlist_lp.md",
        "linkedin_shortlist": directory / preferences.outputs.linkedin_shortlist_file,
        "blocked": directory / preferences.outputs.blocked_file,
        "role_review": directory / preferences.outputs.role_review_file,
        "geography_review": directory / "geography_review.md",
        "summary": directory / preferences.outputs.summary_file,
        "combined_json": directory / preferences.outputs.combined_json_file,
        "combined_csv": directory / preferences.outputs.combined_csv_file,
        "combined_shortlist": directory / preferences.outputs.combined_shortlist_file,
        "deduplicated_shortlist": directory / preferences.outputs.deduplicated_shortlist_file,
        "previous_combined_shortlist": directory / preferences.outputs.previous_combined_shortlist_file,
        "recovered_state": directory / "recovered_shortlist_state.json",
        "shortlist_history": directory / "shortlist_history.json",
        "manual_imports": directory / preferences.outputs.manual_imports_file,
        "email_candidates": directory / preferences.outputs.email_candidates_file,
        "linkedin_email_queue": directory / preferences.outputs.linkedin_email_queue_file,
        "linkedin_rate_limit_state": directory / "linkedin_rate_limit_state.json",
        "email_state": directory / preferences.outputs.email_state_file,
        "application_history": directory / "application_history.json",
        "applications": directory / "applications.md",
        "telegram_raw": directory / preferences.outputs.telegram_raw_file,
        "telegram_checkpoints": directory / preferences.outputs.telegram_checkpoint_file,
        "telegram_failures": directory / preferences.outputs.telegram_failures_file,
        "telegram_audit": directory / preferences.outputs.telegram_audit_file,
        "telegram_shortlist": directory / preferences.outputs.telegram_shortlist_file,
    }
