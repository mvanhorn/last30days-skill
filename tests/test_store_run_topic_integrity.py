"""A finding batch must belong to the topic declared by its run."""

import pytest

import store


@pytest.mark.parametrize("findings", [[], [{"url": "https://example.com/story", "source": "web"}]])
def test_mismatched_topic_cannot_write_run_findings(tmp_path, findings):
    with store.scoped_db(tmp_path / "research.db"):
        first = store.add_topic("Owner")
        second = store.add_topic("Unrelated")
        run = store.record_run(first["id"])
        with pytest.raises(ValueError, match="does not belong"):
            store.store_findings(run, second["id"], findings)
        assert store.get_stats()["total_findings"] == 0
        assert store.get_sightings_for_run(second["id"], run) == []
        if findings:
            assert store.store_findings(run, first["id"], findings) == {"new": 1, "updated": 0}
