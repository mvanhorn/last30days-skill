import threading
import time
from unittest.mock import patch

import pytest

from lib import grounding, perplexity

WINDOW = ("2026-05-01", "2026-06-01")


@pytest.mark.parametrize("backend", ["brave", "exa", "serper", "parallel"])
@pytest.mark.parametrize("explicit", [False, True])
def test_paid_web_search_forwards_run_budget_to_http(backend, explicit):
    cancel = threading.Event()
    deadline = time.monotonic() + 10
    config = {f"{backend.upper()}_API_KEY": "dummy", "_research_deadline": deadline, "_enrich_cancel": cancel}
    if explicit:
        deadline -= 5
        cancel = threading.Event()
    options = {"deadline_monotonic": deadline, "cancel": cancel} if explicit else {}
    with patch.object(grounding.http, "request", return_value={}) as request:
        grounding.web_search("example", WINDOW, config, backend=backend, **options)
    assert request.call_args.kwargs["deadline_monotonic"] == deadline
    assert request.call_args.kwargs["cancel"] is cancel


@pytest.mark.parametrize("stop", ["cancel", "deadline"])
def test_perplexity_both_skips_agent_after_budget_ends(stop):
    cancel = threading.Event()
    config = {
        "PERPLEXITY_API_KEY": "dummy", "LAST30DAYS_PERPLEXITY_MODE": "both",
        "_research_deadline": 20, "_enrich_cancel": cancel,
    }
    clock = 10

    def search_response(*args, **kwargs):
        nonlocal clock
        if stop == "cancel":
            cancel.set()
        else:
            clock = 21
        return {"results": [{"title": "Raw result", "url": "https://example.com/raw",
                             "snippet": "Raw row", "date": "2026-05-15"}]}

    with patch.object(perplexity.http, "post", side_effect=search_response) as post, \
            patch.object(perplexity.time, "monotonic", side_effect=lambda: clock):
        items, artifact = perplexity.search("example", WINDOW, config)
    assert post.call_count == 1
    assert post.call_args.kwargs["deadline_monotonic"] == 20
    assert post.call_args.kwargs["cancel"] is cancel
    assert items[0]["title"] == "Raw result"
    assert artifact["agent"]["error"] == "DeadlineExceeded"


@pytest.mark.parametrize("provider", ["PERPLEXITY_API_KEY", "OPENROUTER_API_KEY"])
def test_foreground_agent_forwards_budget(provider):
    cancel = threading.Event()
    deadline = time.monotonic() + 20
    config = {provider: "dummy", "_research_deadline": deadline, "_enrich_cancel": cancel}
    with patch.object(perplexity.http, "post", return_value={}) as post:
        perplexity.search("example", WINDOW, config)
    assert post.call_args.kwargs["deadline_monotonic"] == deadline
    assert post.call_args.kwargs["cancel"] is cancel
