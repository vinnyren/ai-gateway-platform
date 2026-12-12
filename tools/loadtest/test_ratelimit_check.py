from collections import Counter

from ratelimit_check import verdict


def test_exact_limit_passes() -> None:
    results = {"a": Counter({"200": 30, "429": 30}), "b": Counter({"200": 29, "429": 31})}
    passed, report = verdict(results, rpm=30, tolerance=0.1)
    assert passed
    assert (report["ok_min"], report["ok_max"]) == (29, 30)


def test_over_limit_fails() -> None:
    # 副本间计数未共享时，两副本各放行一份额度
    passed, report = verdict({"a": Counter({"200": 60})}, rpm=30, tolerance=0.1)
    assert not passed
    assert report["over_limit_keys"] == 1


def test_wrongly_rejected_fails() -> None:
    passed, report = verdict({"a": Counter({"200": 10, "429": 50})}, rpm=30, tolerance=0.1)
    assert not passed
    assert report["under_limit_keys"] == 1


def test_unexpected_status_fails() -> None:
    passed, report = verdict({"a": Counter({"200": 30, "500": 1})}, rpm=30, tolerance=0.1)
    assert not passed
    assert report["unexpected_statuses"] == {"500": 1}
