import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "live"))
import story  # noqa: E402


def log(path, *steps):
    with open(path / "transcript.jsonl", "w") as f:
        for i, (tool, given, back) in enumerate(steps):
            f.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": str(i),
                                    "name": "mcp__rainworld__" + tool,
                                    "input": given,
                                }
                            ]
                        },
                    }
                )
                + "\n"
            )
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": str(i),
                                    "content": [{"type": "text", "text": back}],
                                }
                            ]
                        },
                    }
                )
                + "\n"
            )


def test_the_night_belongs_to_the_day_before(tmp_path):
    log(
        tmp_path,
        ("play", {"plan": "go"}, "Chunk ended.\nDay 1 of 9, tick 5"),
        ("python", {"code": "train()"}, "error 0.125"),
        ("wake", {}, "Day 2 of 9, tick 90"),
        ("play", {"plan": "eat"}, "Chunk ended.\nDay 2 of 9, tick 99"),
    )
    days = story.days(tmp_path)
    assert (
        "train()" in story.text_of(days[1])
        and "0.125" in story.text_of(days[1])
        and "eat" not in story.text_of(days[1])
    )
    assert "eat" in story.text_of(days[2]) and len(days) == 2


def test_what_the_log_does_not_say_is_found():
    given = "[DESK RESULT] the error fell from 0.945 to 0.125\nafter 1200 steps of training"
    find = {
        "title": "It trains",
        "text": "The error fell to 0.125 after 1,200 steps.",
        "quote": "the error fell from 0.945 to 0.125",
    }
    good = {"title": "A day", "story": "It trained.", "sofar": "It plays.", "finds": [find]}
    assert story.faults(good, given) == []
    assert [
        i
        for i, _ in story.faults(
            {**good, "finds": [find, {**find, "quote": "the error fell to nothing at all"}]}, given
        )
    ] == [1]
    assert [
        i for i, _ in story.faults({**good, "finds": [{**find, "text": "The error fell to 0.031."}]}, given)
    ] == [0]
    assert [i for i, _ in story.faults({**good, "story": "It walked 7310 steps."}, given)] == [None]
    assert story.faults({**good, "sofar": "See /home/someone"}, given)
