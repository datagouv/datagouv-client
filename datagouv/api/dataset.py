import logging
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from datagouv.api.client import DEFAULT_CLIENT, Client
from datagouv.api.resource import Resource, ResourceCreator
from datagouv.utils.base_object import BaseObject, Creator, assert_auth
from datagouv.utils.errors import DatagouvAPIError
from datagouv.utils.retry import simple_connection_retry

logger = logging.getLogger(__name__)

_valid_resources_sort_attr = {
    "created_at",
    "filesize",
    "format",
    "last_modified",
    "mime",
    "title",
    "url",
}


class Dataset(BaseObject, ResourceCreator):
    _attributes: ClassVar[list[str]] = [
        "archived",
        "badges",
        "contact_points",
        "created_at",
        "deleted",
        "description",
        "description_short",
        "featured",
        "frequency",
        "harvest",
        "internal",
        "last_modified",
        "last_update",
        "metrics",
        "owner",
        "private",
        "quality",
        "spatial",
        "tags",
        "temporal_coverage",
        "title",
        "extras",
        "license",
    ]

    def __init__(
        self,
        id: str,
        fetch: bool = True,
        _client: Client = DEFAULT_CLIENT,
        _from_response: dict | None = None,
    ):
        BaseObject.__init__(self, id, _client)
        self.uri = f"{_client.base_url}/api/1/datasets/{id}/"
        self.front_url = self.uri.replace("/api/1", "")
        if fetch or _from_response:
            self.refresh(_from_response=_from_response)

    def __call__(self, *args, **kwargs):
        return Dataset(*args, **kwargs)

    def refresh(self, _from_response: dict | None = None):
        from datagouv.api.organization import Organization

        BaseObject.refresh(self, _from_response)
        if _from_response:
            resources = _from_response["resources"]
            organization = _from_response["organization"]
        else:
            metadata = self._client.session.get(self.uri).json()
            resources = metadata["resources"]
            organization = metadata["organization"]
        self.resources = (
            [
                Resource(id=r["id"], dataset_id=self.id, _client=self._client, _from_response=r)
                for r in resources
            ]
            if isinstance(resources, list)
            # when coming from api/2 the resources have to be retrieved
            else [
                Resource(id=r["id"], dataset_id=self.id, _client=self._client, _from_response=r)
                for r in self._client.get_all_from_api_query(
                    resources["href"],
                    _ignore_base_url=True,
                )
            ]
        )
        self.organization = (
            Organization(organization["id"], _from_response=organization)
            if organization is not None
            else None
        )

    def download_resources(
        self, folder: Path | str | None = None, resources_types: list[str] | None = None
    ):
        if resources_types is None:
            resources_types = ["main"]
        for res in self.resources:
            if res.type in resources_types:
                if folder is not None:
                    folder_path = Path(folder) if isinstance(folder, str) else folder
                    # Ensure the folder exists
                    folder_path.mkdir(parents=True, exist_ok=True)
                    path = folder_path / f"{res.id}.{res.format}"
                else:
                    path = None
                if self._client.verbose:
                    logger.info(f"Downloading {res.url}")
                res.download(path=path)

    def sort_resources(
        self,
        by: str | None = None,
        *,
        sort_function: Callable[[list[Resource]], list[Resource]] | None = None,
    ) -> None:
        """Sort the dataset's resources using either:
        - a valid Resource attribute and order separated with a dot, e.g. 'title.asc'
        - a given sorting function, that takes and returns a list of Resources
        """
        assert_auth(self._client)
        if by is not None:
            if sort_function is not None:
                warnings.warn(
                    "Both `by` and `sort_function` arguments were provided, only `by` value will be considered"
                )
            assert by.count(".") == 1, "`by` must look like '<sorting_key>.<order>'"
            key, order = by.split(".")
            assert key in _valid_resources_sort_attr, (
                f"Valid sorting keys are: {_valid_resources_sort_attr}"
            )
            assert order in {"asc", "desc"}, "`order` must be either 'asc' or 'desc'"
            sorted_resources = sorted(
                self.resources,
                key=lambda r: getattr(r, key),
            )
            if order == "desc":
                sorted_resources = reversed(sorted_resources)
            sorted_resources = list(sorted_resources)
        elif sort_function is not None:
            sorted_resources = sort_function(self.resources)
        else:
            raise ValueError("`by` or `sort_function` argument must be specified")
        if len(sorted_resources) != len(self.resources):
            raise ValueError("The sorted list has a different number of elements, aborting")
        if len(sorted_resources) != len({r.id for r in sorted_resources}):
            raise ValueError("An id has been duplicated in the sorting process, aborting")
        r = self._client.session.put(
            self.uri + "resources/",
            json=[{"id": r.id} for r in sorted_resources],
        )
        try:
            r.raise_for_status()
        except Exception as e:
            raise DatagouvAPIError(r.text) from e


class DatasetCreator(Creator):
    @simple_connection_retry
    def create(self, payload: dict) -> Dataset:
        assert_auth(self._client)
        if self._client.verbose:
            logger.info(f"Creating dataset '{payload['title']}'")
        r = self._client.session.post(f"{self._client.base_url}/api/1/datasets/", json=payload)
        try:
            r.raise_for_status()
        except Exception as e:
            raise DatagouvAPIError(r.text) from e
        metadata = r.json()
        return Dataset(metadata["id"], _client=self._client, _from_response=metadata)
