from copy import deepcopy

import pytest
from configure_jira import STATUSES, build_update


@pytest.fixture
def workflow():
    """Build a project workflow fixture with existing statuses and transitions."""
    return {
        "statuses": [
            {"id": "1", "name": "To Do", "statusReference": "1", "statusCategory": "TODO"}
        ],
        "workflows": [
            {
                "id": "workflow",
                "scope": {"type": "PROJECT"},
                "isEditable": True,
                "version": {"id": "version", "versionNumber": 4},
                "description": "original",
                "startPointLayout": {},
                "statuses": [{"statusReference": "1", "properties": {}}],
                "transitions": [
                    {
                        "id": "1",
                        "type": "INITIAL",
                        "toStatusReference": "1",
                        "validators": [{"ruleKey": "existing-validator"}],
                    }
                ],
            }
        ],
    }


def test_additive_update_preserves_existing_workflow_and_version(workflow):
    """Verify that adding factory stages preserves existing workflow data."""
    before = deepcopy(workflow)
    update = build_update(workflow)
    assert workflow == before
    updated = update["workflows"][0]
    assert updated["version"] == before["workflows"][0]["version"]
    assert updated["transitions"][0] == before["workflows"][0]["transitions"][0]
    assert update["statuses"][0] == before["statuses"][0]
    assert len({t["id"] for t in updated["transitions"]}) == len(updated["transitions"])
    assert not updated.get("statusMappings")
    assert not updated.get("defaultStatusMappings")


def test_no_update_when_stages_exist(workflow):
    """Ensure a second configuration pass produces no changes."""
    workflow["statuses"] += [{"name": name} for name in STATUSES]
    assert build_update(workflow) is None


def test_refuses_global_workflow(workflow):
    """Prevent the project setup tool from modifying a shared workflow."""
    workflow["workflows"][0]["scope"]["type"] = "GLOBAL"
    with pytest.raises(ValueError, match="project-scoped"):
        build_update(workflow)
