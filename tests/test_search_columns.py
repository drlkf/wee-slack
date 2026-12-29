from slack.slack_search_buffer import format_columns


def test_format_columns():
    rows = [{"name": "#a", "joined": "joined", "purpose": "x"}, {"name": "#long"}]
    assert format_columns(rows, ["name", "joined", "purpose"], " | ") == [
        "#a    | joined | x",
        "#long |        |",
    ]
    assert format_columns(rows, ["purpose", "bogus", "name"], " ") == [
        "x  #a",
        "   #long",
    ]
