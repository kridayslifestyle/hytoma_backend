
from qualification import decide_next


def answer(lead, text):
    updated, response = decide_next(lead, text)
    return updated, response


def assert_reply(response, expected_type):
    assert response is not None
    assert response["type"] == expected_type


def start_customer():
    lead, response = answer(None, "Hi HYTOMA")

    assert lead["flow_version"] == 2
    assert lead["step"] == "v2_project_type"
    assert_reply(response, "sequence")
    assert len(response["messages"]) == 2
    assert response["messages"][0]["type"] == "text"
    assert response["messages"][1]["type"] == "list"

    print("PASS: Separate welcome and project question")
    return lead


def select_project(lead, project="project_3bhk"):
    lead, response = answer(lead, project)

    assert lead["step"] == "v2_automation_type"
    assert lead["project_type"] == "3BHK"
    assert_reply(response, "list")

    print("PASS: Project type saved")
    return lead


def test_full_automation():
    lead = select_project(start_customer())

    lead, response = answer(lead, "automation_full")

    assert lead["automation_type"] == "Full Home Automation"
    assert lead["step"] == "v2_project_status"
    assert_reply(response, "sequence")
    assert len(response["messages"]) == 2
    assert "Great choice" in response["messages"][0]["body"]
    assert response["messages"][1]["type"] == "list"

    print("PASS: Full automation special message")


def test_basic_and_semi():
    for automation_id in (
        "automation_semi",
        "automation_basic",
    ):
        lead = select_project(start_customer())
        lead, response = answer(lead, automation_id)

        assert lead["step"] == "v2_project_status"
        assert_reply(response, "list")

    print("PASS: Semi and Basic skip special message")


def test_completed_project():
    lead = select_project(start_customer())
    lead, _ = answer(lead, "automation_basic")

    lead, response = answer(lead, "status_completed")
    assert lead["step"] == "v2_location"
    assert_reply(response, "text")

    lead, response = answer(lead, "KPHB, Hyderabad")
    assert lead["project_location"] == "KPHB, Hyderabad"
    assert lead["step"] == "v2_visit"

    lead, response = answer(lead, "Friday")
    assert lead["preferred_site_visit"] == "Friday"
    assert lead["status"] == "completed"
    assert lead["step"] == "closed"
    assert "confirm the schedule" in response["body"]

    print("PASS: Completed project to site visit")


def test_one_month():
    for project_status in (
        "status_construction",
        "status_interiors",
    ):
        lead = select_project(start_customer())
        lead, _ = answer(lead, "automation_full")
        lead, _ = answer(lead, project_status)

        assert lead["step"] == "v2_timeline"

        lead, response = answer(lead, "timeline_1")

        assert lead["completion_timeline"] == "Within 1 Month"
        assert lead["step"] == "v2_location"
        assert_reply(response, "text")

        lead, _ = answer(lead, "Vijayawada")
        lead, _ = answer(lead, "Next Monday")

        assert lead["status"] == "completed"

    print("PASS: One-month projects reach site visit")


def test_deferred():
    for project_status in (
        "status_construction",
        "status_interiors",
    ):
        for timeline in ("timeline_2", "timeline_3"):
            lead = select_project(start_customer())
            lead, _ = answer(lead, "automation_semi")
            lead, _ = answer(lead, project_status)

            lead, response = answer(lead, timeline)

            assert lead["status"] == "deferred"
            assert lead["step"] == "closed"
            assert_reply(response, "text")

            if timeline == "timeline_2":
                assert "1–2 months" in response["body"]
            else:
                assert "3 months" in response["body"]

    print("PASS: Deferred projects close correctly")


def test_existing_customer():
    old_lead = {
        "flow_version": 1,
        "step": "status",
        "status": "screening",
        "project_status": None,
        "completion_timeline": None,
        "project_location": None,
        "preferred_site_visit": None,
    }

    updated, response = answer(
        old_lead,
        "status_completed",
    )

    assert updated["step"] == "location"
    assert_reply(response, "text")

    print("PASS: Existing Version 1 customer preserved")


if __name__ == "__main__":
    print("\nHYTOMA VERSION 2 QUALIFICATION TEST\n")

    test_full_automation()
    test_basic_and_semi()
    test_completed_project()
    test_one_month()
    test_deferred()
    test_existing_customer()

    print("\nSUCCESS: All qualification tests passed")
