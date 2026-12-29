from slack.slack_search_buffer import fuzzy_score


def test_fuzzy_score():
    assert fuzzy_score("", "general") == 0
    assert fuzzy_score("gen", "general") == 0
    assert fuzzy_score("GNR", "general") == 7 + 2
    assert fuzzy_score("xyz", "general") is None
    assert fuzzy_score("dvo", "random-dev-team") is None
    assert fuzzy_score("dvo", "devops") == 6 + 1
    assert fuzzy_score("dvo", "dev-ops") == 7 + 2
    assert fuzzy_score("dev", "random-dev-team") == 7
