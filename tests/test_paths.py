from __future__ import annotations

from job_assistant.config import load_preferences
from job_assistant.paths import output_paths


def test_output_paths_preserve_configured_keys_and_filenames(tmp_path):
    preferences = load_preferences()
    outputs = preferences.outputs.model_copy(update={"directory": str(tmp_path)})
    preferences = preferences.model_copy(update={"outputs": outputs})

    paths = output_paths(preferences)

    expected_filenames = {
        "raw": outputs.raw_file,
        "lp_store": "linkedin_posts.json",
        "lp_decisions": "linkedin_posts_decisions.jsonl",
        "lp_review": "linkedin_posts_review.md",
        "lp_exchange": "linkedin_posts_cases.jsonl",
        "lp_schema": "linkedin_posts_schema.json",
        "lp_instructions": "linkedin_posts_instructions.txt",
        "lp_shortlist": "shortlist_lp.md",
        "headhunter_shortlist": outputs.headhunter_shortlist_file,
        "linkedin_shortlist": outputs.linkedin_shortlist_file,
        "blocked": outputs.blocked_file,
        "role_review": outputs.role_review_file,
        "geography_review": "geography_review.md",
        "summary": outputs.summary_file,
        "combined_json": outputs.combined_json_file,
        "combined_csv": outputs.combined_csv_file,
        "combined_shortlist": outputs.combined_shortlist_file,
        "deduplicated_shortlist": outputs.deduplicated_shortlist_file,
        "previous_combined_shortlist": outputs.previous_combined_shortlist_file,
        "shortlist_history": "shortlist_history.json",
        "recovered_state": "recovered_shortlist_state.json",
        "manual_imports": outputs.manual_imports_file,
        "email_candidates": outputs.email_candidates_file,
        "linkedin_email_queue": outputs.linkedin_email_queue_file,
        "linkedin_rate_limit_state": "linkedin_rate_limit_state.json",
        "email_state": outputs.email_state_file,
        "application_history": "application_history.json",
        "applications": "applications.md",
        "telegram_raw": outputs.telegram_raw_file,
        "telegram_checkpoints": outputs.telegram_checkpoint_file,
        "telegram_failures": outputs.telegram_failures_file,
        "telegram_audit": outputs.telegram_audit_file,
        "telegram_shortlist": outputs.telegram_shortlist_file,
    }
    assert set(paths) == {"dir", *expected_filenames}
    assert paths["dir"] == tmp_path
    assert {key: path.name for key, path in paths.items() if key != "dir"} == expected_filenames
