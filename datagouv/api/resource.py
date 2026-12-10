import logging
import re
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import ClassVar

import niquests

from datagouv.api.client import DEFAULT_CLIENT, Client
from datagouv.utils.base_object import BaseObject, Creator, assert_auth
from datagouv.utils.errors import DatagouvAPIError
from datagouv.utils.retry import simple_connection_retry

logger = logging.getLogger(__name__)

OPERATORS = {
    "sort": "sort",
    "==": "exact",
    "!=": "differs",
    "isnull": "isnull",
    "isnotnull": "isnotnull",
    "contains": "contains",
    "notcontains": "notcontains",
    "in": "in",
    "notin": "notin",
    ">": "strictly_greater",
    ">=": "greater",
    "<": "strictly_less",
    "<=": "less",
}
OPERATORS = OPERATORS | {v: v for k, v in OPERATORS.items() if k != v}


class Resource(BaseObject):
    _dataset = None
    _profile = None
    _columns = None
    _attributes: ClassVar[list[str]] = [
        "checksum",
        "created_at",
        "description",
        "filesize",
        "filetype",
        "format",
        "harvest",
        "internal",
        "last_modified",
        "mime",
        "preview_url",
        "schema",
        "title",
        "type",
        "url",
        "extras",
    ]

    def __init__(
        self,
        id: str,
        dataset_id: str | None = None,
        is_communautary: bool = False,
        fetch: bool = True,
        _from_response: dict | None = None,
        _client: Client = DEFAULT_CLIENT,
    ):
        super().__init__(id, _client)
        if not dataset_id:
            response = self.get_api2_metadata()
            # we prevent another api call because we have the metadata here
            dataset_id, _from_response = response["dataset_id"], response["resource"]
        self.dataset_id = dataset_id
        self.uri = (
            f"{_client.base_url}/api/1/datasets/{self.dataset_id}/resources/{self.id}/"
            if not is_communautary and self.dataset_id is not None
            else f"{_client.base_url}/api/1/datasets/community_resources/{self.id}/"
        )
        self.front_url = self.uri.replace("/api/1", "").replace("/resources", "/#/resources")
        if fetch or _from_response:
            self.refresh(_from_response=_from_response)
        if fetch and self._client.environment in ["www", "demo"] and self.preview_url:
            self.tabular_api_url = (
                f"https://tabular-api{'.preprod' if self._client.environment == 'demo' else ''}"
                f".data.gouv.fr/api/resources/{self.id}/"
            )

    def __call__(self, *args, **kwargs):
        return Resource(*args, **kwargs)

    def refresh(self, _from_response: dict | None = None):
        metadata = super().refresh(_from_response)
        self._dataset = None
        return metadata

    def update(self, payload: dict, file_to_upload: str | None = None, timeout: int = 30):
        assert_auth(self._client)
        if file_to_upload:
            if self.filetype != "file":
                raise ValueError(
                    "This resource is not static, you can't upload a file. "
                    "To modify the URL it points to, please use the `url` field in the payload."
                )
            if self._client.verbose:
                logger.info(f"⬆️ Posting file {file_to_upload} into {self.uri}")
            try:
                with open(file_to_upload, "rb") as f:
                    r = self._client.session.post(
                        f"{self.uri}upload/",
                        files={"file": f},
                        timeout=timeout,
                    )
            except niquests.Timeout as e:
                raise TimeoutError(
                    "The upload reached the timeout, consider setting it higher like:"
                    f" update(..., timeout={timeout * 2})"
                ) from e
            try:
                r.raise_for_status()
            except Exception as e:
                raise DatagouvAPIError(r.text) from e
        return super().update(payload)

    @property
    def dataset(self):
        # we cannot instanciate the dataset in the init, because it would infinitely loop
        # between the dataset and its resources (each one creating the other)
        # it makes more sense that a dataset has its resources instantiated at init
        # so resources must have dataset as a separate method
        from datagouv.api.dataset import Dataset

        if self._dataset is None:
            dataset = Dataset(self.dataset_id, _client=self._client)
            self._dataset = dataset
        return self._dataset

    @property
    def profile(self):
        if self._profile is None:
            self._fetch_profile()
        return self._profile

    @property
    def columns(self):
        if self._columns is None:
            self._fetch_profile()
        return self._columns

    def _assert_tabular(self):
        if not getattr(self, "tabular_api_url", None):
            raise AttributeError("This resource does not have available tabular data.")

    def _fetch_profile(self):
        self._assert_tabular()
        try:
            self._profile: dict = self._client.session.get(
                self.tabular_api_url + "profile/"
            ).json()["profile"]
            self._columns: list[str] = self._profile["header"]
        except Exception as e:
            raise AttributeError(
                "Could not reach Tabular API, related attributes will not be available."
            ) from e

    def _iter_download(self, chunk_size: int = 8192, **kwargs):
        # the file may be hosted by a third party, the API key must not be sent
        headers = {"X-API-KEY": None} | (kwargs.pop("headers", None) or {})
        with self._client.session.get(self.url, stream=True, headers=headers, **kwargs) as r:
            try:
                r.raise_for_status()
            except Exception as e:
                raise DatagouvAPIError(r.text) from e
            yield from r.iter_content(chunk_size=chunk_size)

    def download_buffer(
        self,
        chunk_size: int = 8192,
        max_mib: float | None = 95,
        **kwargs,
    ) -> BytesIO:
        """Download the file into memory and return it as a BytesIO buffer.

        The response is streamed in chunks and accumulated in memory.
        Use `chunk_size` to control read granularity and `max_mib` to
        enforce an upper size limit to prevent excessive memory usage.

        Note:
            100 MB ≈ 95 MiB.
        """

        max_bytes = None if max_mib is None else int(max_mib * 1024**2)

        buf = BytesIO()
        total = 0

        for chunk in self._iter_download(chunk_size=chunk_size, **kwargs):
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise ValueError(
                    f"Response too large (> {max_mib} MiB). Consider increasing `max_mib` value."
                )
            buf.write(chunk)

        buf.seek(0)
        return buf

    def download(self, path: Path | str | None = None, chunk_size: int = 8192, **kwargs) -> Path:
        """Download the resource into the specified path (or the best found path if not specified).
        Return the path as a pathlib.Path object"""
        if path is None:
            found = re.findall("[^/]+$", self.url)
            if found and "." in found[0]:
                # url seems to be ending with the file's name, we use it
                path = Path(found[0])
            else:
                head = self._client.session.head(self.url, headers={"X-API-KEY": None})
                if head.status_code == 200 and head.headers.get("content-disposition"):
                    # check if the headers indicate a filename
                    found = re.findall(
                        r"filename\*?=\"?(?P<filename>[^;\"]+)\"?",
                        head.headers["content-disposition"],
                    )
                    if found:
                        path = Path(found[0])
                if path is None and self.format is not None:
                    # fall back on <resource_id>.<format> if possible
                    path = Path(f"{self.id}.{self.format}")
                if path is None:
                    raise ValueError(
                        "Could not build a good file name, please specify the `path` argument"
                    )
        if isinstance(path, str):
            path = Path(path)
        # Ensure parent directory exists
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            f.writelines(self._iter_download(chunk_size))
        return path

    def get_api2_metadata(self) -> dict:
        r = self._client.session.get(f"{self._client.base_url}/api/2/datasets/resources/{self.id}/")
        try:
            r.raise_for_status()
        except Exception as e:
            raise DatagouvAPIError(r.text) from e
        return r.json()

    @simple_connection_retry
    def check_if_more_recent_update(
        self,
        dataset_id: str,
    ) -> bool:
        """
        Checks whether any resource of the specified dataset has been updated more recently
        than the specified resource
        """
        resources = self._client.session.get(
            f"{self._client.base_url}/api/1/datasets/{dataset_id}/",
            headers={"X-fields": "resources{internal{last_modified_internal}}"},
        ).json()["resources"]
        latest_update = self._client.session.get(
            f"{self._client.base_url}/api/2/datasets/resources/{self.id}/",
            headers={"X-fields": "resource{internal{last_modified_internal}}"},
        ).json()["resource"]["internal"]["last_modified_internal"]
        return any(r["internal"]["last_modified_internal"] > latest_update for r in resources)

    def rows(
        self, filters: list[tuple[str, str, str] | tuple[str, str]] | None = None
    ) -> Iterator[dict]:
        self._assert_tabular()
        if filters and self._profile is None:
            self._fetch_profile()
        data_url = self.tabular_api_url + "data/"
        if not filters:
            return self._client.get_all_from_api_query(
                data_url,
                next_page="links.next",
                _ignore_base_url=True,
            )
        data_url += "?"
        for filter in filters:
            if len(filter) == 2:
                col, op = filter
                self._raise_bad_col_or_op(col, op)
                data_url += f"{col}__{OPERATORS[op]}&"
            elif len(filter) == 3:
                col, op, val = filter
                self._raise_bad_col_or_op(col, op)
                data_url += f"{col}__{OPERATORS[op]}={val}&"
            else:
                raise ValueError("Filters must be of length 2 or 3.")
        return self._client.get_all_from_api_query(
            data_url[:-1],  # popping the last "&" by construction
            next_page="links.next",
            _ignore_base_url=True,
        )

    def _raise_bad_col_or_op(self, col: str, op: str) -> None:
        if col not in self._columns:
            raise ValueError(f"`{col}` is not a valid column. Available columns: {self._columns}")
        if op not in OPERATORS:
            raise ValueError(
                f"`{op}` is not a valid operator. Available operators: {list(OPERATORS)}"
            )


class ResourceCreator(Creator):
    @simple_connection_retry
    def create_remote(
        self,
        payload: dict,
        dataset_id: str | None = None,
        is_communautary: bool = False,
    ) -> Resource:
        """Create a resource that references a data stored somewhere else on the internet."""
        if dataset_id and self.__class__.__name__ == "Dataset":
            raise ValueError(
                "When creating a resource from a dataset, you should't specify a dataset_id"
            )
        assert_auth(self._client)
        if not dataset_id:
            if self.__class__.__name__ == "Dataset":
                dataset_id = self.id
            else:
                raise ValueError("A dataset_id must be specified")
        if is_communautary:
            url = f"{self._client.base_url}/api/1/datasets/community_resources/"
            payload["dataset"] = {"class": "Dataset", "id": dataset_id}
        else:
            url = f"{self._client.base_url}/api/1/datasets/{dataset_id}/resources/"
        if self._client.verbose:
            logger.info(f"🆕 Creating '{payload['title']}' for {url}")
        if "filetype" not in payload:
            payload.update({"filetype": "remote"})
        if "type" not in payload:
            payload.update({"type": "main"})
        r = self._client.session.post(url, json=payload)
        try:
            r.raise_for_status()
        except Exception as e:
            raise DatagouvAPIError(r.text) from e
        metadata = r.json()
        return Resource(
            metadata["id"], dataset_id=dataset_id, _client=self._client, _from_response=metadata
        )

    @simple_connection_retry
    def create_static(
        self,
        file_to_upload: str,  # the path of the file
        payload: dict,
        dataset_id: str | None = None,
        is_communautary: bool = False,
    ) -> Resource:
        """Create a resource by uploading a file on datagouv storage."""
        if dataset_id and self.__class__.__name__ == "Dataset":
            raise ValueError(
                "When creating a resource from a dataset, you should't specify a dataset_id"
            )
        assert_auth(self._client)
        if not dataset_id:
            if self.__class__.__name__ == "Dataset":
                dataset_id = self.id
            else:
                raise ValueError("A dataset_id must be specified")
        url = f"{self._client.base_url}/api/1/datasets/{dataset_id}/upload/"
        if is_communautary:
            url += "community/"
        if self._client.verbose:
            logger.info(f"🆕 Creating '{payload['title']}' for {file_to_upload}")
        with open(file_to_upload, "rb") as f:
            r = self._client.session.post(url, files={"file": f})
        try:
            r.raise_for_status()
        except Exception as e:
            raise DatagouvAPIError(r.text) from e
        metadata = r.json()
        resource_id = metadata["id"]
        r = Resource(
            id=resource_id,
            dataset_id=dataset_id,
            is_communautary=is_communautary,
            _client=self._client,
            _from_response=metadata,
        )
        if "type" not in payload:
            payload.update({"type": "main"})
        r.update(payload=payload)
        return r
