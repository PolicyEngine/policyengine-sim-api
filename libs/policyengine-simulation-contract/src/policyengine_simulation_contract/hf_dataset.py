"""Hugging Face dataset reference helpers.

The gateway image is intentionally small and does not install
``huggingface_hub``. These helpers use the same REST endpoint as
``HfApi.dataset_info(repo_id, revision=...)`` so both gateway and worker
code can validate explicit dataset revisions without adding another runtime
dependency to the gateway.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
HF_REQUEST_TIMEOUT_SECONDS = 30
# An hf:// URI names the organization, the repo and the in-repo path.
_URI_ORG_REPO_PATH_PART_COUNT = 3


class HuggingFaceDatasetReferenceError(ValueError):
    """Raised when a Hugging Face dataset reference is invalid."""


@dataclass(frozen=True)
class HFDatasetReference:
    """An ``hf://`` dataset URI split into Hub repo, in-repo path and revision.

    ``revision`` is None when the URI carries no ``@revision`` pin.
    """

    repo_id: str
    path: str
    revision: str | None


def _hf_token() -> str | None:
    return os.environ.get("HUGGING_FACE_TOKEN")


def is_valid_dataset_revision(revision: str) -> bool:
    """Return whether the revision can be used as a trailing URI pin."""
    return (
        bool(revision)
        and "@" not in revision
        and not any(char.isspace() for char in revision)
    )


def parse_hf_dataset_uri(dataset_uri: str) -> HFDatasetReference | None:
    """Parse an ``hf://`` dataset artifact URI.

    PolicyEngine release manifests use ``hf://org/repo/path@revision``. The
    Hub API needs ``org/repo`` and ``revision`` separately, while path
    validation needs the artifact path within the repo. The scheme is
    spelled ``hf://`` and the final raw ``@`` introduces the revision. A path
    containing a literal ``@`` needs an explicit pin, such as ``@main``.
    """
    stripped_uri = dataset_uri.strip()
    if not stripped_uri.startswith("hf://"):
        return None

    without_scheme = stripped_uri.removeprefix("hf://")
    path_with_repo, revision = (
        without_scheme.rsplit("@", maxsplit=1)
        if "@" in without_scheme
        else (without_scheme, None)
    )
    parts = path_with_repo.split("/", maxsplit=2)
    valid_location = (
        len(parts) == _URI_ORG_REPO_PATH_PART_COUNT
        and all(parts[:2])
        and not any(char.isspace() for char in "/".join(parts[:2]))
        and all(part.strip() for part in parts[2].split("/"))
    )
    if (
        stripped_uri != dataset_uri
        or not valid_location
        or (revision is not None and not is_valid_dataset_revision(revision))
    ):
        msg = f"Invalid Hugging Face dataset URI: {dataset_uri!r}"
        raise HuggingFaceDatasetReferenceError(msg)
    return HFDatasetReference(
        repo_id=f"{parts[0]}/{parts[1]}",
        path=parts[2],
        revision=revision,
    )


@lru_cache
def _fetch_hf_dataset_revision(
    repo_id: str,
    revision: str,
    token: str | None,
) -> dict[str, Any]:
    url = (
        f"{HF_ENDPOINT}/api/datasets/"
        f"{quote(repo_id, safe='/')}/revision/{quote(revision, safe='')}"
    )
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    request = Request(url, headers=headers)  # noqa: S310  # Hub API URL: the HF_ENDPOINT base (https by default) and quoted path parts
    try:
        with urlopen(request, timeout=HF_REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310  # the Hub API request built above
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.reason or f"HTTP {exc.code}"
        msg = (
            f"Hugging Face dataset revision {repo_id}@{revision} was not found: "
            f"{detail}"
        )
        raise HuggingFaceDatasetReferenceError(msg) from exc
    except (OSError, URLError, json.JSONDecodeError) as exc:
        msg = (
            f"Unable to validate Hugging Face dataset revision "
            f"{repo_id}@{revision}: {exc}"
        )
        raise HuggingFaceDatasetReferenceError(msg) from exc


def _siblings_contain_path(payload: dict[str, Any], path: str) -> bool | None:
    siblings = payload.get("siblings")
    if not isinstance(siblings, list):
        return None

    seen_file_listing = False
    for sibling in siblings:
        if not isinstance(sibling, dict):
            continue
        name = sibling.get("rfilename") or sibling.get("path")
        if isinstance(name, str):
            seen_file_listing = True
            if name == path:
                return True
    return False if seen_file_listing else None


def validate_hf_dataset_uri(dataset_uri: str) -> str:
    """Validate an explicit ``hf://`` dataset URI if it pins a revision."""
    parsed = parse_hf_dataset_uri(dataset_uri)
    if parsed is None or parsed.revision is None:
        return dataset_uri

    payload = _fetch_hf_dataset_revision(parsed.repo_id, parsed.revision, _hf_token())
    contains_path = _siblings_contain_path(payload, parsed.path)
    if contains_path is False:
        msg = (
            f"Hugging Face dataset revision {parsed.repo_id}@{parsed.revision} "
            f"does not contain artifact {parsed.path!r}"
        )
        raise HuggingFaceDatasetReferenceError(msg)
    return dataset_uri


def with_hf_revision_unvalidated(dataset_uri: str, revision: str) -> str:
    """Pin an HF artifact without looking up its revision on the Hub."""
    parsed = parse_hf_dataset_uri(dataset_uri)
    if parsed is None:
        return dataset_uri
    if not is_valid_dataset_revision(revision):
        msg = f"Invalid dataset revision: {revision!r}"
        raise HuggingFaceDatasetReferenceError(msg)
    return f"hf://{parsed.repo_id}/{parsed.path}@{revision}"


def with_hf_revision(dataset_uri: str, revision: str) -> str:
    """Return ``dataset_uri`` pinned to ``revision`` and validate it on the Hub."""
    return validate_hf_dataset_uri(with_hf_revision_unvalidated(dataset_uri, revision))
