"""Regression: accented names must match the same name written in ASCII."""

from lib import employer_site

PAGE = (
    "<html><body><main>"
    "<h1>Jose Alvarez</h1>"
    "<p>Head of Operations at Foo Freight</p>"
    "</main></body></html>"
)

ACCENTED_PAGE = (
    "<html><body><main>"
    "<h1>José Álvarez</h1>"
    "<p>Head of Operations at Foo Freight</p>"
    "</main></body></html>"
)


def test_accented_name_folds_to_ascii_tokens():
    assert employer_site._tokens("José Álvarez") == ["jose", "alvarez"]


def test_accented_name_matches_ascii_page():
    found = employer_site._read_page(
        PAGE, "https://foo.example/team", employer_site._tokens("José Álvarez"), "foo.example",
    )

    assert found is not None


def test_ascii_name_matches_accented_page():
    found = employer_site._read_page(
        ACCENTED_PAGE, "https://foo.example/team", employer_site._tokens("Jose Alvarez"), "foo.example",
    )

    assert found is not None
