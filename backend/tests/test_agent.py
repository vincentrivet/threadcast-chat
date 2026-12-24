from pydantic_ai.messages import ModelRequest, UserPromptPart

from app.agent import _last_user_text


def test_last_user_text_of_a_request_merged_with_an_unanswered_message():
    merged = ModelRequest(parts=[UserPromptPart(content="unanswered"), UserPromptPart(content="latest")])
    assert _last_user_text([merged]) == "latest"
