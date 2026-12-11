from src.recording_files import recording_retry_delay


def test_failed_recorder_exit_has_a_real_cooldown():
    assert recording_retry_delay(255, 10) == 60
    assert recording_retry_delay(1, 120) == 300


def test_successful_exit_keeps_the_existing_short_recheck_window():
    assert recording_retry_delay(0, 10) == 0
