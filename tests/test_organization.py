from unittest.mock import patch

import pytest
from conftest import (
    DATAGOUV_URL,
    ORGANIZATION_ID,
    OWNER_ID,
    dataservice_metadata,
    dataset_metadata,
    organization_metadata,
)

from datagouv.api.client import Client
from datagouv.api.dataservice import Dataservice
from datagouv.api.dataset import Dataset
from datagouv.api.organization import Organization
from datagouv.utils.base_object import BaseObject


def test_organization_instance(organization_api_call):
    assert isinstance(Client().organization(ORGANIZATION_ID), Organization)


def test_organization_attributes_and_methods(organization_api_call):
    client = Client()
    o = client.organization(ORGANIZATION_ID)
    with patch("niquests.Session.get") as mock_func:
        o_from_response = Organization(
            organization_metadata["id"], _from_response=organization_metadata
        )
        # when instanciating from a response, we don't call the API another time
        mock_func.assert_not_called()
    for attribute in (
        [
            "id",
            "uri",
            "front_url",
            "datasets",
            "dataservices",
            "create_dataset",
            "create_dataservice",
        ]
        + Organization._attributes
        + [method for method in dir(BaseObject) if not method.startswith("__")]
    ):
        assert attribute in dir(o)
        assert attribute in dir(o_from_response)


def test_authentification_assertion():
    client = Client()
    with pytest.raises(PermissionError):
        client.create_organization({"name": "Nom"})
    o_from_response = Organization(
        organization_metadata["id"], _from_response=organization_metadata
    )
    with pytest.raises(PermissionError):
        o_from_response.delete()
    for method in [
        "update",
        "update_extras",
        "delete_extras",
        "create_dataset",
        "create_dataservice",
    ]:
        with pytest.raises(PermissionError):
            getattr(o_from_response, method)({})

    # can't create a dataset from an organizaton and specify an organization or owner
    with pytest.raises(ValueError):
        o_from_response.create_dataset({"title": "Titre", "organization": ORGANIZATION_ID})
    with pytest.raises(ValueError):
        o_from_response.create_dataset({"title": "Titre", "owner": OWNER_ID})

    # same constraint when creating an API (dataservice) from an organization
    with pytest.raises(ValueError):
        o_from_response.create_dataservice({"title": "Titre", "organization": ORGANIZATION_ID})
    with pytest.raises(ValueError):
        o_from_response.create_dataservice({"title": "Titre", "owner": OWNER_ID})


def test_datasets(niquests_mock):
    niquests_mock.get(f"{DATAGOUV_URL}api/1/organizations/{ORGANIZATION_ID}/datasets/").respond(
        json={"data": [dataset_metadata], "next_page": None}
    )
    o_from_response = Organization(ORGANIZATION_ID, _from_response=organization_metadata)
    datasets = list(o_from_response.datasets)
    assert len(datasets) == 1
    assert isinstance(datasets[0], Dataset)


def test_dataservices(niquests_mock):
    niquests_mock.get(f"{DATAGOUV_URL}api/1/dataservices/?organization={ORGANIZATION_ID}").respond(
        json={"data": [dataservice_metadata], "next_page": None}
    )
    o_from_response = Organization(ORGANIZATION_ID, _from_response=organization_metadata)
    dataservices = list(o_from_response.dataservices)
    assert len(dataservices) == 1
    assert isinstance(dataservices[0], Dataservice)


def test_organization_no_fetch():
    with patch("niquests.Session.get") as mock_func:
        o = Organization(ORGANIZATION_ID, fetch=False)
        mock_func.assert_not_called()
    assert all(getattr(o, a, None) is None for a in Organization._attributes)
    assert o.uri


def test_organization_create(niquests_mock):
    niquests_mock.post("https://www.data.gouv.fr/api/1/organizations/").respond(
        json=organization_metadata,
        status_code=201,
    )

    client = Client(api_key="test-api-key")

    payload = {
        "name": "New organization",
        "description": "A nice description",
    }

    created_organization = client.create_organization(payload)

    assert isinstance(created_organization, Organization)
    for attr in Organization._attributes:
        assert getattr(created_organization, attr) == organization_metadata[attr]


def test_organization_update(organization_api_call, niquests_mock):
    updated_metadata = organization_metadata.copy()
    payload = {
        "name": "Updated Oragnization Name",
        "description": "Updated description",
    }
    niquests_mock.put(f"https://www.data.gouv.fr/api/1/organizations/{ORGANIZATION_ID}/").respond(
        json=updated_metadata | payload,
        status_code=200,
    )

    client = Client(api_key="test-api-key")
    organization = client.organization(ORGANIZATION_ID)

    response = organization.update(payload)

    assert response.status_code == 200
    for attr in payload.keys():
        assert getattr(organization, attr) == payload[attr]


def test_organization_delete(organization_api_call, niquests_mock):
    niquests_mock.delete(
        f"https://www.data.gouv.fr/api/1/organizations/{ORGANIZATION_ID}/"
    ).respond(status_code=204)

    client = Client(api_key="test-api-key")
    organization = client.organization(ORGANIZATION_ID)

    response = organization.delete()

    assert response.status_code == 204
