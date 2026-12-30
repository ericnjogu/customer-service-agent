import pytest
from stage_instructions import SKILLS, stage_prompt


@pytest.mark.parametrize("stage", SKILLS)
def test_every_stage_receives_its_vendored_guidance_and_repository_rules(stage):
    """Check that each stage receives its own skill and the project rules."""
    prompt = stage_prompt(stage, "Investigate the supplied issue")
    assert f"Current stage: {stage}" in prompt
    assert "Customer-service factory adaptation" in prompt
    assert "Do not bypass tests or hooks" in prompt
    assert "Pull request branch policy" in prompt
    assert prompt.endswith("Task to evaluate:\nInvestigate the supplied issue")


def test_unknown_stage_cannot_select_an_arbitrary_skill_path():
    """Prevent stage names from being used to read arbitrary files."""
    with pytest.raises(KeyError):
        stage_prompt("../unreviewed", "Task")
