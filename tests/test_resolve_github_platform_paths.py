"""Regression: GitHub platform paths are not owners or repos."""

from lib import resolve


def test_platform_paths_are_not_read_as_a_github_user():
    items = [
        {"url": "https://github.com/apps/dependabot", "title": "", "snippet": ""},
        {
            "url": "https://github.com/marketplace/actions/setup-node",
            "title": "",
            "snippet": "",
        },
    ]

    assert resolve._extract_github_user(items) == ""


def test_platform_paths_are_not_read_as_repos():
    items = [
        {"url": "https://github.com/apps/dependabot", "title": "", "snippet": ""},
        {
            "url": "https://github.com/marketplace/actions/setup-node",
            "title": "",
            "snippet": "",
        },
        {"url": "https://github.com/sponsors/hijacked", "title": "", "snippet": ""},
    ]

    assert resolve._extract_github_repos(items) == []


def test_real_owner_still_wins_over_platform_noise():
    items = [
        {"url": "https://github.com/vercel/next.js", "title": "", "snippet": ""},
        {"url": "https://github.com/apps/dependabot", "title": "", "snippet": ""},
        {"url": "https://github.com/apps/dependabot", "title": "", "snippet": ""},
    ]

    assert resolve._extract_github_user(items) == "vercel"
