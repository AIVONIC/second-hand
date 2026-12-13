"""The glasses app's behaviour is locked; the headset client (?client=pico) gets device-neutral wording."""

import hashlib

import pytest

from secondhand import agent, report

# sha256 of SYSTEM as shipped to the glasses app (commit 76607f6). Changing the glasses prompt is a decision:
# change it, then update this.
GLASSES_SYSTEM_SHA256 = "dc225f02f9936cfebecd0120eaa4c96dc03454a21a0f71e366ee92c7cfc39e85"


def _report(client: str) -> report.Report:
    return report.Report(id="abcd1234", written={}, started=0.0, finished=60.0, model="Muse Spark (Meta Model API)",
                         seconds=1.0, client=client)


def test_glasses_prompt_is_unchanged():
    assert hashlib.sha256(agent.SYSTEM.encode()).hexdigest() == GLASSES_SYSTEM_SHA256
    assert agent.system_for("glasses") is agent.SYSTEM


def test_glasses_pdf_wording_is_unchanged():
    r = _report("glasses")
    assert report.footer_text(r) == "Written by Muse Spark (Meta Model API) from the Second Hand job log. Job abcd1234."
    assert report.photos_heading(r) == "Photos from the glasses"
    assert report.Report(id="x", written={}, started=0, finished=1, model="m", seconds=0).client == "glasses"


def test_pico_prompt_names_no_device():
    s = agent.system_for("pico").lower()
    for word in ("ray-ban", "meta", "glasses", "phone", "into their ear"):
        if word == "phone":
            assert "the phone" not in s.replace("never mention a phone", "")
        else:
            assert word not in s, word
    assert "you are emma" in s and "where you stop them" in s  # the rules themselves are all still there


def test_pico_pdf_names_no_device_and_no_model():
    r = _report("pico")
    assert report.footer_text(r) == "Written from the Second Hand job log. Job abcd1234."
    assert report.photos_heading(r) == "Photos from the job"
    assert r.summary()["model"] == ""
    assert _report("glasses").summary()["model"] == "Muse Spark (Meta Model API)"
    assert "brand name" in report.WRITE_NEUTRAL and "brand name" not in report.WRITE


def test_unknown_client_is_an_error():
    with pytest.raises(KeyError):
        agent.system_for("pcio")
