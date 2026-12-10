"""Requirement tables the SDD reader recognizes."""

from fprime_auto_checklist.checks import _requirements


def _load(tmp_path, text):
    path = tmp_path / "sdd.md"
    path.write_text(text)
    return _requirements.load_requirements([path])


def test_requirement_header_table(tmp_path):
    reqs = _load(tmp_path, (
        "Requirement | Description | Verification Method\n"
        "----------- | ----------- | -------------------\n"
        "CD-001 | The component shall X | Unit Test\n"
    ))
    assert [(r.req_id, r.verification) for r in reqs] == [("CD-001", "Unit Test")]


def test_name_and_id_tables_under_a_requirements_heading(tmp_path):
    reqs = _load(tmp_path, (
        "## 2. Requirements\n\n"
        "| Name | Description | Validation |\n"
        "|---|---|---|\n"
        "| SVC-VERSION-001 | `Svc::Version` shall report versions | Unit Test |\n\n"
        "### 2.1 Derived requirements\n\n"
        "| ID | Description | Rationale | Validation |\n"
        "|---|---|---|---|\n"
        "| SVC-VERSION-002 | It shall do Y | Because | Inspection |\n"
    ))
    assert [(r.req_id, r.verification) for r in reqs] == [
        ("SVC-VERSION-001", "Unit Test"),
        ("SVC-VERSION-002", "Inspection"),
    ]


def test_name_tables_outside_a_requirements_heading_are_not_requirements(tmp_path):
    reqs = _load(tmp_path, (
        "## 2. Requirements\n\nNone.\n\n"
        "## 3. Design\n\n"
        "| Name | Description |\n"
        "|---|---|\n"
        "| schedIn | Rate group input |\n\n"
        "| ID | Description | Validation |\n"
        "|---|---|---|\n"
        "| 0x10 | An opcode | n/a |\n"
    ))
    assert reqs == []


def test_placeholder_table_with_a_repeated_divider_has_no_requirements(tmp_path):
    reqs = _load(tmp_path, "## Requirements\n| Name | Description | Validation |\n|---|---|---|\n|---|---|---|\n")
    assert reqs == []
