"""Library search, filters and facets through the HTTP API, with a fake model for tags."""

import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tests.analysis.fakes import VALID_ANALYSIS, Call, FakeGenerator
from tests.analysis.test_api import wait_until_finished
from tests.auth.helpers import FakeGoogle
from tests.documents.helpers import ClientFactory, Users, upload

# filename, content, tags, doc_type
LIBRARY = [
    (
        "hosting-contract.txt",
        "Master services agreement. Uptime commitment of 99.9 percent. "
        "Termination with sixty days notice.",
        ["contract", "sla"],
        "contract",
    ),
    (
        "q4-report.txt",
        "Quarterly report. Warehouse uptime improved. Revenue grew in Europe.",
        ["report", "finance"],
        "report",
    ),
    (
        "standup-notes.md",
        "Notes from standup. Discussed the contract renewal with Northwind.",
        ["meeting", "contract"],
        "notes",
    ),
    ("uptime.txt", "Monitoring dashboard description.", ["monitoring"], "manual"),
]
BOB_LIBRARY = [("bob-uptime.txt", "Bob private uptime figures.", ["bobtag"], "report")]


def respond(call: Call) -> str:
    for _filename, content, tags, doc_type in LIBRARY + BOB_LIBRARY:
        if content in call.prompt:
            return json.dumps({**VALID_ANALYSIS, "tags": tags, "doc_type": doc_type})
    raise AssertionError("unexpected prompt")


@pytest.fixture
def users(
    client_factory: ClientFactory, fake_google: FakeGoogle, signing_key: rsa.RSAPrivateKey
) -> Users:
    users = Users(
        client_factory(generator=FakeGenerator(responder=respond)), fake_google, signing_key
    )
    for name, library in (("alice", LIBRARY), ("bob", BOB_LIBRARY)):
        with users.acting_as(name) as client:
            ids = [upload(client, f, content.encode()).json()["id"] for f, content, *_ in library]
            for document_id in ids:
                assert wait_until_finished(client, document_id)["status"] == "ready"
    return users


def search(client: TestClient, **params: Any) -> Any:
    response = client.get("/api/documents", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def names(body: Any) -> list[str]:
    return [item["filename"] for item in body["items"]]


# --- full-text search --------------------------------------------------------


def test_finds_words_in_filenames_and_content_best_first(users: Users) -> None:
    with users.acting_as("alice") as client:
        body = search(client, q="uptime")

    assert body["total"] == 3
    assert names(body)[0] == "uptime.txt"  # filename matches weigh most
    assert set(names(body)) == {"uptime.txt", "hosting-contract.txt", "q4-report.txt"}


def test_matches_word_forms(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert names(search(client, q="discussing")) == ["standup-notes.md"]


def test_content_matches_carry_a_highlighted_snippet(users: Users) -> None:
    with users.acting_as("alice") as client:
        items = {item["filename"]: item for item in search(client, q="uptime")["items"]}

    snippet = items["hosting-contract.txt"]["snippet"]
    assert "".join(part["text"] for part in snippet).startswith("Master services agreement.")
    assert [part["text"] for part in snippet if part["match"]] == ["Uptime"]
    assert all("\x02" not in part["text"] and "\x03" not in part["text"] for part in snippet)
    assert items["uptime.txt"]["snippet"] is None  # matched on its name only


def test_plain_listing_has_no_snippets(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert all(item["snippet"] is None for item in search(client)["items"])


def test_quoted_phrases_and_exclusions(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert names(search(client, q='"contract renewal"')) == ["standup-notes.md"]
        assert "q4-report.txt" not in names(search(client, q="uptime -warehouse"))


def test_part_of_a_filename_matches(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert names(search(client, q="stand")) == ["standup-notes.md"]
        assert names(search(client, q="q4-rep")) == ["q4-report.txt"]


@pytest.mark.parametrize("q", ["the and of", "'\"&|!():*<>\\%_", "   "])
def test_odd_queries_never_error(users: Users, q: str) -> None:
    with users.acting_as("alice") as client:
        body = search(client, q=q)
    assert body["items"] == [] or q.strip() == ""


def test_overlong_query_is_rejected(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert client.get("/api/documents", params={"q": "x" * 201}).status_code == 422


def test_search_results_are_paginated(users: Users) -> None:
    with users.acting_as("alice") as client:
        first = search(client, q="uptime", page_size=2)
        second = search(client, q="uptime", page_size=2, page=2)

    assert first["total"] == second["total"] == 3
    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert not set(names(first)) & set(names(second))


def test_newest_sort_overrides_relevance(users: Users) -> None:
    with users.acting_as("alice") as client:
        body = search(client, q="uptime", sort="newest")
    assert names(body) == ["uptime.txt", "q4-report.txt", "hosting-contract.txt"]


# --- filters -----------------------------------------------------------------


def test_filters_by_tag_type_and_status(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert set(names(search(client, tag="contract"))) == {
            "hosting-contract.txt",
            "standup-notes.md",
        }
        assert names(search(client, doc_type="notes")) == ["standup-notes.md"]
        assert search(client, status="ready")["total"] == 4
        assert search(client, status="pending")["total"] == 0
        assert names(search(client, q="uptime", tag="finance")) == ["q4-report.txt"]
        assert search(client, tag="no-such-tag")["items"] == []


@pytest.mark.parametrize("params", [{"status": "deleted"}, {"sort": "random"}, {"tag": "x" * 41}])
def test_invalid_filters_are_rejected(users: Users, params: dict[str, str]) -> None:
    with users.acting_as("alice") as client:
        assert client.get("/api/documents", params=params).status_code == 422


def test_facets_count_tags_and_types(users: Users) -> None:
    with users.acting_as("alice") as client:
        facets = client.get("/api/facets").json()

    assert facets["tags"][0] == {"value": "contract", "count": 2}
    assert {"value": "monitoring", "count": 1} in facets["tags"]
    assert len(facets["tags"]) == 6
    assert sorted(t["value"] for t in facets["doc_types"]) == [
        "contract",
        "manual",
        "notes",
        "report",
    ]


# --- isolation ---------------------------------------------------------------


def test_search_never_returns_another_users_documents(users: Users) -> None:
    with users.acting_as("alice") as client:
        assert "bob-uptime.txt" not in names(search(client, q="uptime"))
        assert search(client, q="Bob private figures")["items"] == []
        assert search(client, tag="bobtag")["items"] == []
        assert search(client, q="bob")["items"] == []
    with users.acting_as("bob") as client:
        assert names(search(client, q="uptime")) == ["bob-uptime.txt"]
        assert search(client, q="Northwind")["items"] == []
        assert search(client, tag="contract")["items"] == []


def test_facets_only_count_own_documents(users: Users) -> None:
    with users.acting_as("bob") as client:
        facets = client.get("/api/facets").json()

    assert facets == {
        "tags": [{"value": "bobtag", "count": 1}],
        "doc_types": [{"value": "report", "count": 1}],
    }
