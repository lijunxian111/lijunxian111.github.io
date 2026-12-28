import json
import os
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from scholarly import ProxyGenerator, scholarly


SCHOLAR_ID = os.environ.get(
    "GOOGLE_SCHOLAR_ID",
    "U-b_eXkAAAAJ",
).strip()

RESULTS_DIR = Path(__file__).resolve().parent / "results"
TIMEOUT_SECONDS = 15 * 60


def timeout_handler(signum, frame):
    raise TimeoutError("Google Scholar request exceeded 15 minutes.")


def setup_connection():
    """
    Default: connect directly.

    Optional:
    Set SCHOLAR_PROXY to a proxy URL you already maintain.
    Never print the URL because it may contain credentials.
    """
    proxy_url = os.environ.get("SCHOLAR_PROXY", "").strip()

    if not proxy_url:
        print("Using direct access to Google Scholar.", flush=True)
        return

    print("Configuring the supplied proxy...", flush=True)

    proxy_generator = ProxyGenerator()
    success = proxy_generator.SingleProxy(
        http=proxy_url,
        https=proxy_url,
    )

    if not success:
        raise RuntimeError("The configured Scholar proxy is unavailable.")

    scholarly.use_proxy(proxy_generator, proxy_generator)
    print("Configured proxy enabled.", flush=True)


def is_nonnegative_integer(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
    )


def validate_author(author):
    if not isinstance(author, dict):
        raise RuntimeError("Scholar returned an invalid author response.")

    if not author.get("name"):
        raise RuntimeError("Scholar response is missing the author name.")

    if author.get("scholar_id") != SCHOLAR_ID:
        raise RuntimeError("Scholar returned a different author profile.")

    if not is_nonnegative_integer(author.get("citedby")):
        raise RuntimeError(
            "Scholar response is missing a valid total citation count."
        )

    publications = author.get("publications")

    if not isinstance(publications, list) or not publications:
        raise RuntimeError("Scholar returned no publication records.")

    seen_ids = set()

    for publication in publications:
        if not isinstance(publication, dict):
            raise RuntimeError("Scholar returned an invalid publication.")

        publication_id = publication.get("author_pub_id")

        if (
            not isinstance(publication_id, str)
            or not publication_id.startswith(f"{SCHOLAR_ID}:")
        ):
            raise RuntimeError("A publication has an invalid profile ID.")

        # These IDs become filenames.
        if "/" in publication_id or "\\" in publication_id:
            raise RuntimeError("A publication ID contains a path separator.")

        if publication_id in seen_ids:
            raise RuntimeError("Scholar returned a duplicate publication ID.")

        seen_ids.add(publication_id)

        if not is_nonnegative_integer(
            publication.get("num_citations")
        ):
            raise RuntimeError(
                f"Missing or invalid citation count for {publication_id}."
            )


def make_badge(count):
    return {
        "schemaVersion": 1,
        "label": "citations",
        "message": str(count),
    }


def write_results(author):
    publications = {
        publication["author_pub_id"]: publication
        for publication in author["publications"]
    }

    output_author = dict(author)
    output_author["updated"] = datetime.now(timezone.utc).isoformat()
    output_author["publications"] = publications

    documents = {
        "gs_data.json": output_author,
        "gs_data_shieldsio.json": make_badge(author["citedby"]),
    }

    for publication_id, publication in publications.items():
        documents[f"{publication_id}_shieldsio.json"] = make_badge(
            publication["num_citations"]
        )

    # Serialize everything before writing any output.
    serialized = {
        filename: json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ) + "\n"
        for filename, document in documents.items()
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    for filename, content in serialized.items():
        destination = RESULTS_DIR / filename
        temporary = destination.with_name(destination.name + ".tmp")

        try:
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(destination)
        finally:
            if temporary.exists():
                temporary.unlink()

    print(
        f"Generated citation data for {len(publications)} publications.",
        flush=True,
    )
    print(f"Total citations: {author['citedby']}", flush=True)
    print(f"Updated: {output_author['updated']}", flush=True)


def main():
    signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(TIMEOUT_SECONDS)

    try:
        if not SCHOLAR_ID:
            raise RuntimeError("GOOGLE_SCHOLAR_ID is empty.")

        setup_connection()

        print(
            f"Fetching Google Scholar profile: {SCHOLAR_ID}",
            flush=True,
        )

        author = scholarly.search_author_id(SCHOLAR_ID)

        if not author:
            raise RuntimeError("Scholar returned an empty author profile.")

        print("Fetching citation counts and publications...", flush=True)

        author = scholarly.fill(
            author,
            sections=["basics", "indices", "counts", "publications"],
        )

        validate_author(author)

        print(f"Author: {author['name']}", flush=True)
        write_results(author)
        return 0

    except Exception as error:
        print(
            f"ERROR: {type(error).__name__}: {error}",
            file=sys.stderr,
            flush=True,
        )
        print(
            "Citation update failed. Do not publish this run's output; "
            "keep the previously published data.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    finally:
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main())
