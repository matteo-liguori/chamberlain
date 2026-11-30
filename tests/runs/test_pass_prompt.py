from chamberlain.runs.schedule import pass_prompt


def test_pass_prompt_titles_the_chat_with_the_pass_day_in_day_first_order() -> None:
    prompt = pass_prompt(
        "morning", "mail", "Europe/Rome", day="2026-11-30", dispatch_token="a" * 32
    )

    assert prompt.startswith(
        'First, use `set_thread_title` to title this chat "Mail check 30/11/2026"'
    )
