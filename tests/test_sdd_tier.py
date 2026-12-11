"""SDD tier grading: where the introduction may sit."""

from fprime_auto_checklist.checks.check_sdd import SddThresholds, grade_sdd

PROSE = "This component does a thing for its callers and reports what it did in some detail every time it runs. "
REQS = "| Name | Description | Validation |\n|---|---|---|\n| X-001 | The X shall do a thing. | Unit Test |\n"


def tier(text):
    return grade_sdd(text, SddThresholds())["tier"]


def test_intro_under_title_then_requirements_is_not_bronze():
    text = f"# Svc::X\n\n{PROSE}\n\n## Requirements\n\n{REQS}\n## Design\n\n{PROSE}\n"
    assert tier(text) == "silver"


def test_intro_under_its_own_heading_still_counts():
    text = f"# Svc::X\n\n## Introduction\n\n{PROSE}\n\n## Requirements\n\n{REQS}\n## Design\n\n{PROSE}\n"
    assert tier(text) == "silver"


def test_no_intro_anywhere_is_bronze():
    text = f"# Svc::X\n\n## Requirements\n\n{REQS}\n## Design\n\n{PROSE}\n\n## Usage\n\n{PROSE}\n"
    assert tier(text) == "bronze"


def test_title_intro_alone_is_bronze():
    text = f"# Svc::X\n\n{PROSE}\n\n## Requirements\n\n{REQS}\n"
    assert tier(text) == "bronze"


def test_placeholder_title_intro_falls_back_to_first_section():
    text = f"# Svc::X\n\nTODO describe the component here in at least fifteen words so that it would otherwise count as filled prose.\n\n## Requirements\n\n{REQS}\n## Design\n\n{PROSE}\n"
    assert tier(text) == "bronze"
