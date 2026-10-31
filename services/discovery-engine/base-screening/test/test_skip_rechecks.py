from base_screening.skip_rechecks import (
    next_skip_recheck_stage,
    skip_recheck_days,
    skip_recheck_seconds,
)


def test_skip_recheck_ladder_advances_and_keeps_final_stage() -> None:
    stages: list[str] = []
    current = None
    for _ in range(6):
        current = next_skip_recheck_stage(current)
        stages.append(current)

    assert stages == [
        "RECHECK10",
        "RECHECK30",
        "RECHECK100",
        "RECHECK300",
        "RECHECK1000",
        "RECHECK1000",
    ]
    assert [skip_recheck_days(stage) for stage in stages[:5]] == [
        10,
        30,
        100,
        300,
        1000,
    ]
    assert skip_recheck_seconds("RECHECK10") == 10 * 24 * 60 * 60
