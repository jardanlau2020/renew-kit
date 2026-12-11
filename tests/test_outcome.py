from renewkit.outcome import Outcome, classify_status


def test_error_outcomes_are_the_determined_bad_ones_and_unknown():
    """v0.7.0：UNKNOWN 从「绿」移进「红」——读不到数等于不知道续没续上。"""
    for o in (Outcome.FAILED, Outcome.NOT_ADVANCED, Outcome.NO_TARGET, Outcome.UNKNOWN):
        assert o.is_error is True, o
        assert o.exit_code == 1, o


def test_harmless_outcomes_stay_green():
    for o in (Outcome.RENEWED, Outcome.SKIPPED, Outcome.ALREADY_MAX,
              Outcome.TRANSIENT, Outcome.NEEDS_HUMAN):
        assert o.is_error is False, o
        assert o.exit_code == 0, o


def test_unknown_is_red_but_distinct_from_failure():
    """UNKNOWN 红，但不能和 FAILED 混成一个语义 —— 告警文案要能分开。"""
    assert Outcome.UNKNOWN is not Outcome.FAILED
    assert Outcome.UNKNOWN is not Outcome.SKIPPED
    assert Outcome.UNKNOWN is not Outcome.NEEDS_HUMAN
    assert Outcome.UNKNOWN.icon == "🟡"
    assert Outcome.NEEDS_HUMAN.icon == "🙋"


def test_needs_human_is_the_old_harmless_unknown():
    """「⏰ 需人手續期」「已停泊不动手」这类不该标红，它们走 NEEDS_HUMAN。"""
    assert Outcome.NEEDS_HUMAN.is_error is False
    assert Outcome.NEEDS_HUMAN.exit_code == 0


def test_exit_codes():
    assert Outcome.FAILED.exit_code == 1
    assert Outcome.TRANSIENT.exit_code == 0
    assert Outcome.SKIPPED.exit_code == 0


def test_classify_status():
    assert classify_status(200) is Outcome.RENEWED
    assert classify_status(204) is Outcome.RENEWED
    # Cloudflare 522 是上游故障，不能算失败
    assert classify_status(522) is Outcome.TRANSIENT
    assert classify_status(503) is Outcome.TRANSIENT
    assert classify_status(429) is Outcome.TRANSIENT
    assert classify_status(0) is Outcome.TRANSIENT
    assert classify_status(401) is Outcome.FAILED
    assert classify_status(404) is Outcome.FAILED
