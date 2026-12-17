"""Review provenance version for the span benchmark harness."""

from __future__ import annotations

HARNESS_VERSION = 3
MIN_COLLECTION_EVIDENCE_VERSION = 3

# Append the normalized source digest for each new version. The test lists the
# sources that can change the contents of a job or what a panel model sees.
HARNESS_SOURCE_DIGESTS = {
    1: "e302497acfab1849ff3822dcbe69782a25e03fbee9b3a84912e97e6c504321cb",
    2: "cd3d73bc1695556a463b3c849b46dbc2b0cb8c6acb7e8e2d0bbffc30b5a0a08c",
    3: "af7e5f87d2890b90766450f706664488d651811a02d54a09ec5121cb6e375940",
}


def require_current_harness_version(job_id: str, marker: object) -> None:
    version = marker.get("harness_version") if isinstance(marker, dict) else None
    if type(version) is not int or version != HARNESS_VERSION:
        raise ValueError(
            f"Job {job_id} requires harness_version {HARNESS_VERSION} (found {version!r}). "
            "Rebuild the job from saved replies with collection evidence using --relocate, "
            "or re-collect the missing evidence in a normal panel run. Then re-export the review."
        )
