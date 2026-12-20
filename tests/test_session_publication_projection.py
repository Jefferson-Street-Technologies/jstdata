"""Canonical Session documents can use the existing publication wire model."""

import json

import pytest

from jstdata.investigation.analytical import AnalyticalConfig, ObservationCite
from jstdata.investigation.model import InvestigationError, Query, QueryRemark
from jstdata.investigation.session import InvestigationBlock, Note, Session
from jstdata.ops.curation import publication_projection


def test_publication_projects_only_explicit_document_and_dependencies():
    session = Session.new(
        "local-session-id",
        title="Private Session title",
        description="Private Session description",
        annotations="Private Session annotations",
    )
    session.migrated_from = {
        "project": "private-project",
        "investigation": "old-local-id",
    }
    session.workspace.metric.append("private-staged-resource")
    session.queries.update(
        {
            3: Query(id=3, name="Unselected query", metric=["private-query-resource"]),
            7: Query(
                id=7,
                name="Selected query",
                metric=["gdp"],
                entity=["usa"],
                remarks=[QueryRemark(text="Unselected legacy remark")],
            ),
            9: Query(
                id=9,
                name="View dependency",
                metric=["inflation"],
                entity=["egypt"],
                in_report=False,
            ),
        }
    )
    session.notes.update(
        {
            "private-note": Note(
                id="private-note", text="Unselected Note text", query_id=7
            ),
            "selected-note": Note(
                id="selected-note",
                title="Visible title",
                text="Visible Note text",
                view=AnalyticalConfig.from_query("inline-view", session.queries[9]),
                citations=[
                    ObservationCite(
                        series=["observation-series"],
                        metric="inflation",
                        entity="egypt",
                        from_="2025-01-01",
                    )
                ],
            ),
        }
    )
    session.investigation.title = "Report title"
    session.investigation.blocks = [
        InvestigationBlock("markdown", content="Opening text"),
        InvestigationBlock("note", ref="selected-note"),
        InvestigationBlock("query", ref="7"),
        InvestigationBlock("markdown", content="Closing text"),
    ]

    report = session.to_publication_investigation()
    assert report.id == session.id  # publication history still uses the local id
    assert list(report.queries) == [9, 7]
    assert session.queries[9].in_report is False
    assert session.queries[7].remarks[0].text == "Unselected legacy remark"
    payload, _ = publication_projection(
        report, include_workspace=False, include_actions=False
    )
    assert payload["title"] == "Report title"
    assert [query["id"] for query in payload["queries"]] == [7, 9]  # legacy wire
    assert payload["queries"][1]["remarks"][0]["series"] == ["observation-series"]
    assert payload["queries"][1]["remarks"][0]["from"] == "2025-01-01"
    overview = payload["annotations"]
    assert (
        overview.index("Opening text")
        < overview.index("Visible Note text")
        < overview.index("Closing text")
    )
    wire = json.dumps(payload)
    for private in (
        "Private Session",
        "private-project",
        "old-local-id",
        "local-session-id",
        "private-staged-resource",
        "Unselected query",
        "private-query-resource",
        "Unselected legacy remark",
        "Unselected Note text",
        "inline-view",
    ):
        assert private not in wire


def test_empty_document_does_not_promote_local_content_and_dangling_refs_fail():
    session = Session.new("local", title="Private")
    session.queries[1] = Query(id=1, metric=["private"], in_report=True)
    report = session.to_publication_investigation()
    assert report.title == "Investigation"
    assert report.queries == {}
    session.investigation.blocks.append(InvestigationBlock("note", ref="missing"))
    with pytest.raises(InvestigationError, match="missing Note"):
        session.to_publication_investigation()
