import time

import survey_vertical_crs as svc


def test_survey_names_preserves_input_order(monkeypatch):
    def fake_survey(name):
        if name == "first":
            time.sleep(0.05)
        return {"name": name}

    monkeypatch.setattr(svc, "survey_dataset", fake_survey)

    rows = svc.survey_names(["first", "second", "third"], workers=3)

    assert [row["name"] for row in rows] == ["first", "second", "third"]
