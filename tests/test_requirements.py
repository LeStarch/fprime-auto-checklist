"""Requirement tables the SDD reader recognizes."""

from fprime_auto_checklist.checks import _requirements


def _load(tmp_path, text):
    path = tmp_path / "sdd.md"
    path.write_text(text)
    return _requirements.load_requirements([path])


def test_requirement_header_table(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "Requirement | Description | Verification Method\n"
            "----------- | ----------- | -------------------\n"
            "CD-001 | The component shall X | Unit Test\n"
        ),
    )
    assert [(r.req_id, r.verification) for r in reqs] == [("CD-001", "Unit Test")]


def test_name_and_id_tables_under_a_requirements_heading(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## 2. Requirements\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| SVC-VERSION-001 | `Svc::Version` shall report versions | Unit Test |\n\n"
            "### 2.1 Derived requirements\n\n"
            "| ID | Description | Rationale | Validation |\n"
            "|---|---|---|---|\n"
            "| SVC-VERSION-002 | It shall do Y | Because | Inspection |\n"
        ),
    )
    assert [(r.req_id, r.verification) for r in reqs] == [
        ("SVC-VERSION-001", "Unit Test"),
        ("SVC-VERSION-002", "Inspection"),
    ]


def test_name_tables_outside_a_requirements_heading_are_not_requirements(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## 2. Requirements\n\nNone.\n\n"
            "## 3. Design\n\n"
            "| Name | Description |\n"
            "|---|---|\n"
            "| schedIn | Rate group input |\n\n"
            "| ID | Description | Validation |\n"
            "|---|---|---|\n"
            "| 0x10 | An opcode | n/a |\n"
        ),
    )
    assert reqs == []


def test_placeholder_table_with_a_repeated_divider_has_no_requirements(tmp_path):
    reqs = _load(tmp_path, "## Requirements\n| Name | Description | Validation |\n|---|---|---|\n|---|---|---|\n")
    assert reqs == []


def test_escaped_pipe_stays_inside_its_cell(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## Requirements\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| R-001 | It shall emit IV \\| ciphertext \\| MAC | Unit Test |\n"
        ),
    )
    assert [(r.description, r.verification) for r in reqs] == [("It shall emit IV | ciphertext | MAC", "Unit Test")]


def test_sub_headings_stay_inside_the_requirements_section(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## 2. Requirements\n\n"
            "### 2.1 Functional\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| R-001 | It shall X | Unit Test |\n\n"
            "## 3. Design\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| schedIn | Rate group port | none |\n"
        ),
    )
    assert [r.req_id for r in reqs] == ["R-001"]


def test_headings_inside_code_fences_are_ignored(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## Requirements\n\n"
            "```sh\n# a note\n```\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| R-001 | It shall X | Unit Test |\n\n"
            "## Build\n\n"
            "```sh\n# install requirements\n```\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| zlib | Compression | none |\n"
        ),
    )
    assert [r.req_id for r in reqs] == ["R-001"]


def test_tables_without_a_verification_column_under_the_heading_are_not_requirements(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## Requirements\n\n"
            "| Name | Description | Validation |\n"
            "|---|---|---|\n"
            "| R-001 | It shall X | Unit Test |\n\n"
            "| Name | Description |\n"
            "|---|---|\n"
            "| schedIn | Rate group port |\n"
        ),
    )
    assert [r.req_id for r in reqs] == ["R-001"]


def test_verification_column_wins_over_validation_and_id_over_name(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## Requirements\n\n"
            "| Name | ID | Description | Validation Status | Verification Method |\n"
            "|---|---|---|---|---|\n"
            "| Startup | R-001 | It shall X | Draft | Unit Test |\n"
        ),
    )
    assert [(r.req_id, r.verification) for r in reqs] == [("R-001", "Unit Test")]


def test_checklist_is_not_a_requirement_source(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "sdd.md").write_text("# X\n")
    (docs / "checklist.md").write_text("# X\n")
    assert [p.name for p in _requirements.default_requirement_files(tmp_path)] == ["sdd.md"]


def test_design_tables_with_an_id_and_a_requirements_trace_column_are_not_requirements(tmp_path):
    reqs = _load(
        tmp_path,
        (
            "## Requirements\n\n"
            "| Name | Description | Verification |\n|---|---|---|\n"
            "| BA-001 | The component shall X | Unit Test |\n\n"
            "## Design\n\n"
            "| Command | ID | Description | Arguments | Requirements |\n|---|---|---|---|---|\n"
            "| `BA_SetMode` | 0 (0x0) | Set the mode | mode: OpState | BA-001 |\n\n"
            "| Record | ID | Type | Description | Requirements |\n|---|---|---|---|---|\n"
            "| `ComBufferRecord` | 0 | `U8 array` | Buffer | BA-001 |\n"
        ),
    )
    assert [r.req_id for r in reqs] == ["BA-001"]


def test_an_id_table_with_a_verification_column_is_still_requirements(tmp_path):
    reqs = _load(
        tmp_path,
        ("| ID | Requirements | Verification |\n|---|---|---|\n| BA-002 | The component shall Y | Inspection |\n"),
    )
    assert [(r.req_id, r.verification) for r in reqs] == [("BA-002", "Inspection")]


def test_a_table_whose_first_column_is_id_is_still_a_requirements_table(tmp_path):
    reqs = _load(
        tmp_path,
        "## Design\n\n| ID | Requirements |\n|---|---|\n| BA-002 | The component shall Y |\n",
    )
    assert [r.req_id for r in reqs] == ["BA-002"]
