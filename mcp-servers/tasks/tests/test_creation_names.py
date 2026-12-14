"""The asker's own name stays off a creation unless they typed it (2026-12-14)."""
import pytest

import creation_names as N

NAME = ["Ralph Benitez", "Ralph", "Benitez"]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(N, "_HEARD", {})


def test_the_parts_of_a_name_worth_looking_for():
    assert N.name_words("Ralph Benitez") == NAME
    assert N.name_words("  ana ") == ["ana"]
    # Everyday words and short parts are never treated as a name.
    assert N.name_words("May Grace") == [] and N.name_words("Jo Li") == []
    assert N.name_words(None) == []


def test_only_what_the_person_typed_counts_and_only_for_a_while(monkeypatch):
    N.heard("Ana@Example.com", [
        {"role": "system", "content": "You are talking to Ralph"},
        {"role": "user", "content": [{"type": "text", "text": "a bake sale poster"},
                                      {"type": "image_url", "image_url": {}}]},
        {"role": "assistant", "content": "Ralph, sure"},
        {"role": "user", "content": "make it warm"}])
    said = N.said_by("ana@example.com")
    assert "bake sale poster" in said and "make it warm" in said and "Ralph" not in said
    assert N.said_by("bob@example.com") is None
    t = N.time.monotonic()
    monkeypatch.setattr(N.time, "monotonic", lambda: t + N.HEARD_SECONDS + 1)
    assert N.said_by("ana@example.com") is None


@pytest.mark.parametrize("ask, said, out", [
    ("A poster for Ralph's weekend bake sale", "a poster for a weekend bake sale", ["Ralph"]),
    ("A chart, figures given by Ralph Benitez", "a chart of my sales", NAME),
    ("A sign for Ralph's Kitchen", "a sign for Ralph's Kitchen, my bakery", []),
    ("A sign for RALPH'S KITCHEN", "a sign for ralph's kitchen", []),
    ("A poster for Ralph's bake sale", None, []),
    ("A poster for Maria's bake sale", "a poster for Maria's bake sale", []),
])
def test_a_name_in_the_brief_they_never_typed(ask, said, out):
    assert N.unasked(NAME, ask, said) == out


@pytest.mark.parametrize("ask, out", [
    ("A poster for Ralph's weekend bake sale.", "A poster for weekend bake sale."),
    ("Monthly sales, figures given by Ralph.", "Monthly sales, figures given."),
    ("Made by Ralph for the team", "for the team"),
])
def test_the_brief_without_it(ask, out):
    assert N.without(ask, ["Ralph"]) == out


def test_a_page_showing_it_has_a_problem_and_its_code_does_not():
    shown = "<p class='ralph'>RALPH'S KITCHEN PRESENTS</p>"
    assert "the name of the person who asked" in N.problem(shown, ["Ralph"], "a poster", "a poster")
    hidden = "<style>.ralph{}</style><script>var Ralph = 1</script><p class='Ralph'>Bake Sale</p>"
    assert N.problem(hidden, ["Ralph"], "a poster", "a poster") == ""


@pytest.mark.parametrize("page, asked, bad", [
    ("<p>Presented by the Hall Committee</p>", "a bake sale poster", True),
    ("<p>Presented by the Hall Committee</p>", "a poster, presented by the Hall Committee", False),
    ("<p>THE BAKERY PRESENTS</p>", "a bake sale poster", True),
    ("<p>Wrap your presents early</p>", "a christmas poster", False),
    ("<p>Santa's Presents</p>", "a poster about christmas presents", False),
    ("<h1>Bake Sale</h1><p>Cookies and brownies</p>", "a bake sale poster", False),
])
def test_a_credit_line_nobody_asked_for(page, asked, bad):
    assert bool(N.problem(page, [], asked, asked)) is bad


def test_the_last_resort_takes_it_out_of_the_words_only():
    html = ("<html><head><title>Ralph Bake</title><style>.ralph{}</style>"
            "<script>var Ralph = 1</script></head><body><p class='Ralph'>RALPH'S KITCHEN "
            "PRESENTS</p><h1>Bake Sale</h1><p>Made by Ralph</p></body></html>")
    out = N.scrub_html(html, ["Ralph"])
    assert "<style>.ralph{}</style><script>var Ralph = 1</script>" in out
    assert "class='Ralph'" in out
    assert ">KITCHEN PRESENTS<" in out and "<title>Bake</title>" in out
    assert "Made by" not in out and "<h1>Bake Sale</h1>" in out
    assert N.scrub_html(html, []) == html
