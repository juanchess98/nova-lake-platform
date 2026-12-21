"""Alerts on production's health (Module 12, ADR-025)."""

import json

from orchestration import alerts


def health(*kinds):
    return {"environment": "main", "problems": [
        {"kind": kind, "severity": "fail", "message": f"{kind} message."} for kind in kinds]}


def run(cursor, answer, url="", send=None):
    sent, logged = [], []
    cursor, messages = alerts.evaluate(cursor, answer, url, send or (lambda u, text: sent.append((u, text))), logged.append)
    return cursor, messages, sent, logged


def test_one_message_when_a_problem_starts_none_while_it_lasts_one_when_it_ends():
    cursor, messages, sent, _ = run(None, health("feed_stopped", "schedule_stopped"), "https://hook")
    assert len(messages) == 1 and messages[0].startswith("NovaLake main: feed_stopped message.")
    assert "/incidents?env=main" in messages[0] and sent == [("https://hook", messages[0])]
    assert json.loads(cursor) == {"feed_stopped": "feed_stopped message."}  # schedule_stopped shows on the home page only

    again = health("feed_stopped")
    again["problems"][0]["message"] = "a longer outage."  # still open: nothing new
    cursor, messages, sent, _ = run(cursor, again, "https://hook")
    assert messages == [] and sent == []

    cursor, messages, sent, _ = run(cursor, health(), "https://hook")
    assert messages == ["NovaLake main: resolved. a longer outage."]  # its latest words and json.loads(cursor) == {}


def test_without_a_webhook_nothing_leaves_the_machine():
    _, messages, sent, logged = run(None, health("stale"))
    assert messages and sent == [] and logged == messages


def test_a_webhook_that_fails_does_not_fail_the_sensor():
    def broken(url, text):
        raise OSError("connection refused")

    cursor, messages, _, logged = run(None, health("run_failed"), "https://hook", broken)
    assert json.loads(cursor) == {"run_failed": "run_failed message."}
    assert any("The alert webhook failed: OSError" in line for line in logged)


def test_the_sensor_is_defined_running_and_launches_nothing():
    from orchestration.definitions import defs

    sensor = next(s for s in defs.sensors if s.name == alerts.SENSOR_NAME)
    assert sensor.default_status.value == "RUNNING" and sensor.minimum_interval_seconds == alerts.SENSOR_INTERVAL_SECONDS
