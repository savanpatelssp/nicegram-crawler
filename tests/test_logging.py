"""Structured operational logs include task IDs and ignore unrelated secret fields."""

import json
import logging

from nicegram_crawler.core.logging import JsonFormatter


def test_json_formatter_emits_safe_pipeline_context() -> None:
    record = logging.LogRecord(
        "nicegram_crawler.orchestration",
        logging.INFO,
        "orchestration.py",
        10,
        "pipeline job completed",
        (),
        None,
    )
    record.crawl_id = "crawl-fixture"
    record.job_id = "job-fixture"
    record.api_key = "must-not-be-serialized"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["crawl_id"] == "crawl-fixture"
    assert payload["job_id"] == "job-fixture"
    assert "api_key" not in payload
    assert "must-not-be-serialized" not in json.dumps(payload)
