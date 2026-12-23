from .dialog_memory import DialogMemory, DialogTurn, TTL_SECONDS


def test_memory_keeps_three_recent_turns_per_authenticated_device():
    memory = DialogMemory()
    for index in range(5):
        memory.remember("device-a", DialogTurn(f"question {index}", f"answer {index}"))
    memory.remember("device-b", DialogTurn("other question", "other answer"))
    assert [turn.question for turn in memory.history("device-a")] == [
        "question 2", "question 3", "question 4",
    ]
    assert memory.history("device-b") == (DialogTurn("other question", "other answer"),)
    assert memory.history("device-c") == ()


def test_memory_expires_inactive_device_and_clears_on_restart():
    now = 0
    memory = DialogMemory(clock=lambda: now)
    turn = DialogTurn("question", "answer")
    memory.remember("active", turn)
    memory.remember("idle", turn)
    now = TTL_SECONDS - 1
    assert memory.history("active") == (turn,)
    now = TTL_SECONDS
    memory.prune()
    assert memory.history("idle") == ()
    assert memory.history("active") == (turn,)
    assert DialogMemory(clock=lambda: now).history("active") == ()
    memory.clear()
    assert memory.history("active") == ()


def test_memory_bounds_questions_answers_and_paths():
    memory = DialogMemory()
    memory.remember("device", DialogTurn("q" * 2500, "a" * 2000, ("x" * 600,) * 12))
    (turn,) = memory.history("device")
    assert len(turn.question) == 2000
    assert len(turn.answer) == 1200
    assert len(turn.paths) == 8
    assert all(len(path) == 512 for path in turn.paths)
