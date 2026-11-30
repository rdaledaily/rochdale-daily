""""Rochdale" namesakes must not anchor a story as borough news.

Live case, 30 Nov 2026: New York YIMBY's "Construction complete on South
Rochdale playground in Jamaica, Queens" published as Rochdale sport.
"""
from locality_rules import is_local


def test_queens_playground_is_not_local():
    text = ("Construction complete on South Rochdale playground in Jamaica, Queens. "
            "The reconstruction of South Rochdale Playground in Jamaica, Queens, has been completed.")
    assert not is_local(text, "New York YIMBY",
                        "https://newyorkyimby.com/2026/11/construction-complete-on-south-rochdale-playground.html")


def test_rochdale_village_queens_is_not_local():
    assert not is_local("Residents of Rochdale Village in South Jamaica marked the co-op's anniversary.", "QNS", "")


def test_rochdale_massachusetts_is_not_local():
    assert not is_local("Obituary - Leicester/Rochdale, MA. Born in Worcester, Massachusetts.", "Legacy", "")


def test_borough_stories_still_local():
    assert is_local("Rochdale AFC were beaten at Edgeley Park on Saturday.", "Google News", "")
    assert is_local("A Rochdale man who moved to New York has returned to open a cafe in Heywood.", "MEN", "")
    assert is_local("Families visited Queen's Park in Heywood for the festival.", "Rochdale Online", "")
