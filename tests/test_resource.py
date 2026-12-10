import os
from copy import deepcopy
from io import BytesIO
from unittest.mock import patch

import pytest
from conftest import DATASET_ID, RESOURCE_ID, resource_metadata_api1, tabular_api_data

from datagouv.api.client import Client
from datagouv.api.dataset import Dataset
from datagouv.api.resource import Resource
from datagouv.utils.base_object import BaseObject
from datagouv.utils.errors import DatagouvAPIError


def test_resource_instance(static_resource_api2_call):
    assert isinstance(Client().resource(RESOURCE_ID), Resource)


def test_static_resource_instance_with_dataset_id(static_resource_api1_call):
    r = Client().resource(RESOURCE_ID, dataset_id=DATASET_ID)
    assert isinstance(r, Resource)
    assert r.filetype == "file"


def test_remote_resource_instance_with_dataset_id(remote_resource_api1_call):
    r = Client().resource(RESOURCE_ID, dataset_id=DATASET_ID)
    assert isinstance(r, Resource)
    assert r.filetype == "remote"


def test_resource_attributes_and_methods(static_resource_api2_call):
    client = Client()
    r = client.resource(RESOURCE_ID)
    with patch("niquests.Session.get") as mock_func:
        r_from_response = Resource(
            RESOURCE_ID, dataset_id=DATASET_ID, _from_response=resource_metadata_api1
        )
        # when instanciating from a response, we don't call the API another time
        mock_func.assert_not_called()
    for attribute in (
        [
            "id",
            "uri",
            "front_url",
            "dataset",
        ]
        + Resource._attributes
        + [method for method in dir(BaseObject) if not method.startswith("__")]
    ):
        assert attribute in dir(r)
        assert attribute in dir(r_from_response)


def test_authentification_assertion():
    client = Client()
    with pytest.raises(PermissionError):
        client.create_static_resource("path", {"title": "Titre"}, DATASET_ID)
    with pytest.raises(PermissionError):
        client.create_remote_resource({"url": "url", "title": "Titre"}, DATASET_ID)
    r_from_response = Resource(
        RESOURCE_ID, dataset_id=DATASET_ID, _from_response=resource_metadata_api1
    )
    with pytest.raises(PermissionError):
        r_from_response.delete()
    for method in ["update", "update_extras", "delete_extras"]:
        with pytest.raises(PermissionError):
            getattr(r_from_response, method)({})


def test_dataset(dataset_api_call):
    r_from_response = Resource(
        RESOURCE_ID, dataset_id=DATASET_ID, _from_response=resource_metadata_api1
    )
    assert isinstance(r_from_response.dataset, Dataset)


def test_upload_file_into_remote(remote_resource_api2_call):
    client = Client(api_key="SUPER_SECRET")
    res = client.resource(RESOURCE_ID)
    assert res.filetype == "remote"
    with pytest.raises(ValueError):
        res.update({}, "path/to/file.csv")


def test_resource_no_fetch():
    # no fetch only if the dataset_id is given, otherwise we ping api/2
    with patch("niquests.Session.get") as mock_func:
        r = Resource(RESOURCE_ID, DATASET_ID, fetch=False)
        mock_func.assert_not_called()
    assert all(getattr(r, a, None) is None for a in Resource._attributes)
    assert r.uri


@pytest.mark.parametrize(
    "file_name, custom_url, headers, expected_name",
    [
        ("my_file.csv", None, {}, "my_file.csv"),
        (
            None,
            "https://api.insee.fr/melodi/file/DS_ESTIMATION_POPULATION/DS_ESTIMATION_POPULATION_CSV_FR",
            {
                "content-length": "100",
                "content-disposition": 'inline; filename="file.csv"',
            },
            "file.csv",
        ),
        (
            None,
            "https://api.insee.fr/melodi/file/DS_ESTIMATION_POPULATION/DS_ESTIMATION_POPULATION_CSV_FR",
            {},
            f"{RESOURCE_ID}.csv",
        ),
    ],
)
def test_resource_download(
    remote_resource_api1_call,
    file_name,
    custom_url,
    headers,
    expected_name,
    niquests_mock,
):
    r = Client().resource(RESOURCE_ID, dataset_id=DATASET_ID)
    if custom_url:
        r.url = custom_url
        niquests_mock.head(r.url).respond(status_code=200, headers=headers)
    niquests_mock.get(r.url).respond(status_code=200, content=b"a,b,c\n1,2,3")
    local_name = r.download(file_name)
    assert local_name.as_posix() == expected_name
    with open(local_name, "r") as f:
        rows = f.readlines()
    assert rows[0] == "a,b,c\n"
    assert rows[1] == "1,2,3"
    os.remove(local_name)


def test_download_does_not_send_api_key(niquests_mock, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = Resource("id", dataset_id="ds", fetch=False, _client=Client(api_key="SUPER_SECRET"))
    r.url, r.format = "https://example.com/file", "csv"
    head = niquests_mock.head(r.url).respond(status_code=200)
    get = niquests_mock.get(r.url).respond(status_code=200, content=b"a,b,c")
    r.download()
    r.download_buffer(headers={"X-Custom": "kept"})
    requests = [call.request for call in [*head.calls, *get.calls]]
    assert len(requests) == 3
    assert all("X-API-KEY" not in request.headers for request in requests)
    assert requests[-1].headers["X-Custom"] == "kept"


@pytest.mark.parametrize(
    "payload,status_code,text,chunk_size,expect_exception",
    [
        # Success case: yields bytes that reconstruct to payload
        (b"a,b,c\n1,2,3\n", 200, None, 4, False),
        # Error case: raise_for_status triggers on 404
        (None, 404, "not found", 8192, True),
    ],
)
def test_iter_download_http_behaviour(
    niquests_mock, payload, status_code, text, chunk_size, expect_exception
):
    r = Resource("id", dataset_id="ds", fetch=False)
    r.url = "https://example.com/file.csv"

    kwargs = {"status_code": status_code}
    if text is not None:
        kwargs["text"] = text
    elif payload is not None:
        kwargs["content"] = payload
    niquests_mock.get(r.url).respond(**kwargs)

    it = r._iter_download(chunk_size=chunk_size)

    if expect_exception:
        with pytest.raises(DatagouvAPIError):
            next(it)  # trigger request + raise_for_status
    else:
        out = b"".join(it)
        assert out == payload


@pytest.mark.parametrize(
    "chunks,chunk_size,kwargs,max_mib,expect_error,expected_bytes",
    [
        # Happy path
        (
            [b"a,b,c\n", b"1,2,3\n"],
            4,
            {"timeout": 5.0},
            1,
            None,
            b"a,b,c\n1,2,3\n",
        ),
        # Too large
        (
            [b"x" * 600, b"y" * 600],
            8192,
            {},
            0.001,
            (ValueError, r"Response too large"),
            None,
        ),
        # Unlimited
        (
            [b"x" * 10_000, b"y" * 10_000],
            8192,
            {},
            None,
            None,
            b"x" * 10_000 + b"y" * 10_000,
        ),
    ],
)
def test_download_buffer(
    monkeypatch, chunks, chunk_size, kwargs, max_mib, expect_error, expected_bytes
):
    r = Resource("id", dataset_id="ds", fetch=False)
    r.url = "https://example.com/file.csv"

    seen = {}

    def fake_iter_download(*, chunk_size=8192, **inner_kwargs):
        seen["chunk_size"] = chunk_size
        seen["kwargs"] = inner_kwargs
        yield from chunks

    monkeypatch.setattr(r, "_iter_download", fake_iter_download)

    if expect_error:
        exc_type, pattern = expect_error
        with pytest.raises(exc_type, match=pattern):
            r.download_buffer(chunk_size=chunk_size, max_mib=max_mib, **kwargs)
    else:
        buf = r.download_buffer(chunk_size=chunk_size, max_mib=max_mib, **kwargs)
        assert isinstance(buf, BytesIO)
        assert buf.tell() == 0
        assert buf.read() == expected_bytes

    # Verify kwargs are well passed
    assert seen["chunk_size"] == chunk_size
    assert seen["kwargs"] == kwargs


@pytest.mark.parametrize(
    "method,kwargs",
    [
        (
            "create_static_resource",
            {
                "payload": {"title": "New static resource"},
                "file_to_upload": "tests/resource_metadata_api1.json",
                "dataset_id": DATASET_ID,
            },
        ),
        (
            "create_remote_resource",
            {
                "payload": {"title": "New remote resource"},
                "dataset_id": DATASET_ID,
            },
        ),
    ],
)
def test_resource_create(niquests_mock, method, kwargs):
    niquests_mock.post(
        f"https://www.data.gouv.fr/api/1/datasets/{DATASET_ID}/"
        + ("resources/" if "remote" in method else "upload/")
    ).respond(
        json=resource_metadata_api1,
        status_code=201,
    )
    if "static" in method:
        niquests_mock.put(
            f"https://www.data.gouv.fr/api/1/datasets/{DATASET_ID}"
            f"/resources/{resource_metadata_api1['id']}/"
        ).respond(
            json=resource_metadata_api1,
            status_code=200,
        )

    client = Client(api_key="test-api-key")

    created_resource = getattr(client, method)(**kwargs)

    assert isinstance(created_resource, Resource)
    for attr in Resource._attributes:
        assert getattr(created_resource, attr) == resource_metadata_api1[attr]


def test_resource_update(static_resource_api2_call, niquests_mock):
    updated_metadata = resource_metadata_api1.copy()
    payload = {
        "title": "Updated Resource Title",
        "description": "Updated description",
    }

    client = Client(api_key="test-api-key")
    resource = client.resource(RESOURCE_ID)

    niquests_mock.put(
        f"https://www.data.gouv.fr/api/1/datasets/{resource.dataset_id}/resources/{resource.id}/"
    ).respond(
        json=updated_metadata | payload,
        status_code=200,
    )

    response = resource.update(payload)

    assert response.status_code == 200
    for attr, value in payload.items():
        assert getattr(resource, attr) == value


def test_resource_delete(static_resource_api2_call, niquests_mock):
    client = Client(api_key="test-api-key")
    resource = client.resource(RESOURCE_ID)

    niquests_mock.delete(
        f"https://www.data.gouv.fr/api/1/datasets/{resource.dataset_id}/resources/{resource.id}/"
    ).respond(status_code=204)

    response = resource.delete()

    assert response.status_code == 204


def test_not_tabular_resource(custom_object):
    res = custom_object("Resource", {"resource": {"preview_url": None}})
    for attr in ["tabular_api_url", "profile", "columns"]:
        with pytest.raises(AttributeError):
            getattr(res, attr)
    with pytest.raises(AttributeError):
        res.rows()


def test_tabular_resource_instanciation(tabular_resource_api_calls, custom_object):
    res = custom_object(
        "Resource", {"resource": {"preview_url": "https://explore.data.gouv.fr/..."}}
    )
    assert res.tabular_api_url == f"https://tabular-api.data.gouv.fr/api/resources/{res.id}/"
    # not calling tabular on resource instanciation
    assert all(
        getattr(res, att) is None
        for att in [
            "_profile",
            "_columns",
        ]
    )
    # the call has fetched all tabular API data
    assert isinstance(res.profile, dict)
    assert isinstance(res.columns, list)


def test_tabular_resource_data(tabular_resource_api_calls, niquests_mock, custom_object):
    res = custom_object(
        "Resource", {"resource": {"preview_url": "https://explore.data.gouv.fr/..."}}
    )
    first_page = deepcopy(tabular_api_data)
    second_page_url = f"{res.tabular_api_url}data/?page=2&page_size=20"
    first_page["links"]["next"] = second_page_url
    niquests_mock.get(res.tabular_api_url + "data/").respond(json=first_page)
    niquests_mock.get(second_page_url).respond(json=tabular_api_data)
    assert len(list(res.rows())) == len(first_page["data"]) + len(tabular_api_data["data"])


def test_tabular_resource_data_with_filters(
    tabular_resource_api_calls, niquests_mock, custom_object
):
    res = custom_object(
        "Resource", {"resource": {"preview_url": "https://explore.data.gouv.fr/..."}}
    )

    # check that a wrong column name or operator raises an error
    with pytest.raises(ValueError):
        res.rows(filters=[("not_a_column", ">", "6")])

    with pytest.raises(ValueError):
        res.rows(filters=[(res.columns[0], ">>", "6")])

    with pytest.raises(ValueError):
        res.rows(filters=[(res.columns[0], ">", "6", "extra_arg")])

    filters = [
        (res.columns[0], ">", "6"),
        (res.columns[1], "exact", "a"),
        (res.columns[2], "isnotnull"),
    ]
    niquests_mock.get(
        res.tabular_api_url
        + "data/?"
        + f"{res.columns[0]}__strictly_greater=6"
        + f"&{res.columns[1]}__exact=a"
        + f"&{res.columns[2]}__isnotnull"
    ).respond(json=tabular_api_data)
    # just testing that calling the method works
    assert list(res.rows(filters))
