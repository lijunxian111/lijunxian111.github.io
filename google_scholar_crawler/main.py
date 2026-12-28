import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen


AUTHOR_ID = os.environ.get(
    "GOOGLE_SCHOLAR_ID", "U-b_eXkAAAAJ"
).strip()

API_KEY = os.environ.get("SERPAPI_KEY", "").strip()

API_ENDPOINT = "https://serpapi.com/search.json"
RESULTS_DIR = Path(__file__).resolve().parent / "results"

PAGE_SIZE = 100
MAX_PAGES = 20
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT = 90


def require_count(value, label):
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
    ):
        raise RuntimeError(f"Invalid or missing count: {label}")

    return value


def parse_article_count(value, title):
    """Scholar may omit the count for an uncited article."""
    if value is None:
        return 0

    if isinstance(value, str):
        text = value.strip()

        if text in ("", "-", "–", "—"):
            return 0

        text = text.replace(",", "")

        if not re.fullmatch(r"[0-9]+", text):
            raise RuntimeError(
                f"Invalid citation count for article: {title}"
            )

        return int(text)

    return require_count(value, title)


def fetch_page(start):
    params = {
        "engine": "google_scholar_author",
        "author_id": AUTHOR_ID,
        "api_key": API_KEY,
        "hl": "en",
        "num": PAGE_SIZE,
        "start": start,
    }

    request = Request(
        f"{API_ENDPOINT}?{urlencode(params)}",
        headers={"Accept": "application/json"},
    )

    for attempt in range(MAX_ATTEMPTS):
        try:
            with urlopen(
                request,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                data = json.load(response)

        except HTTPError as error:
            # Do not print the URL: it contains the API key.
            status_code = error.code
            error.close()

            retryable = (
                status_code == 429
                or 500 <= status_code < 600
            )

            if retryable and attempt < MAX_ATTEMPTS - 1:
                time.sleep(5 * (attempt + 1))
                continue

            raise RuntimeError(
                f"SerpApi returned HTTP {status_code}. "
                "Check your API key, quota, and service status."
            ) from None

        except (URLError, TimeoutError, OSError):
            if attempt < MAX_ATTEMPTS - 1:
                time.sleep(5 * (attempt + 1))
                continue

            raise RuntimeError(
                "SerpApi network request failed."
            ) from None

        except (ValueError, UnicodeError):
            raise RuntimeError(
                "SerpApi returned invalid JSON."
            ) from None

        if not isinstance(data, dict):
            raise RuntimeError(
                "SerpApi returned an unexpected response."
            )

        if data.get("error"):
            raise RuntimeError(
                "SerpApi reported an API error. "
                "See your SerpApi dashboard for details."
            )

        metadata = data.get("search_metadata")
        if (
            not isinstance(metadata, dict)
            or metadata.get("status") != "Success"
        ):
            raise RuntimeError(
                "SerpApi search did not finish successfully."
            )

        return data

    raise RuntimeError("SerpApi request failed.")


def read_metrics(data):
    cited_by = data.get("cited_by")

    if not isinstance(cited_by, dict):
        raise RuntimeError(
            "Author citation statistics are missing."
        )

    table = cited_by.get("table")

    if not isinstance(table, list):
        raise RuntimeError(
            "Author citation statistics table is missing."
        )

    metrics = {}

    for row in table:
        if not isinstance(row, dict):
            continue

        for key in ("citations", "h_index", "i10_index"):
            entry = row.get(key)

            if isinstance(entry, dict) and "all" in entry:
                metrics[key] = require_count(
                    entry["all"], key
                )

    # Unlike individual uncited articles, a missing author
    # total is treated as an incomplete response.
    if "citations" not in metrics:
        raise RuntimeError(
            "The total citation count is missing."
        )

    return metrics


def normalize_article(article):
    if not isinstance(article, dict):
        raise RuntimeError("Invalid article record.")

    citation_id = article.get("citation_id", "")
    expected = rf"{re.escape(AUTHOR_ID)}:[A-Za-z0-9_-]+"

    if (
        not isinstance(citation_id, str)
        or not re.fullmatch(expected, citation_id)
    ):
        raise RuntimeError(
            "An article has an invalid profile citation ID."
        )

    title = article.get("title")

    if not isinstance(title, str) or not title.strip():
        raise RuntimeError(
            "An article is missing its title."
        )

    cited_by = article.get("cited_by")

    if cited_by is None:
        cited_by = {}

    if not isinstance(cited_by, dict):
        raise RuntimeError(
            f"Invalid citation data for article: {title}"
        )

    count = parse_article_count(
        cited_by.get("value"),
        title,
    )

    return citation_id, {
        "author_pub_id": citation_id,
        "bib": {
            "title": title,
            "author": article.get("authors", ""),
            "citation": article.get("publication", ""),
            "pub_year": article.get("year", ""),
        },
        "num_citations": count,
        "pub_url": article.get("link", ""),
        "citedby_url": cited_by.get("link", ""),
    }


def next_offset(data, current_start):
    pagination = data.get("serpapi_pagination")

    if pagination is None:
        return None

    if not isinstance(pagination, dict):
        raise RuntimeError("Invalid pagination response.")

    next_url = pagination.get("next")

    if not next_url:
        return None

    if not isinstance(next_url, str):
        raise RuntimeError("Invalid pagination URL.")

    # Only extract the offset; do not follow arbitrary URLs.
    query = parse_qs(urlparse(next_url).query)
    offset = query.get("start") or query.get("cstart")

    try:
        next_start = int(offset[0])
    except (TypeError, ValueError, IndexError):
        raise RuntimeError(
            "Invalid pagination offset."
        ) from None

    if next_start <= current_start:
        raise RuntimeError("Pagination did not advance.")

    return next_start


def fetch_author():
    first_page = None
    publications = {}
    start = 0
    pages_read = 0

    for _ in range(MAX_PAGES):
        print(
            f"Fetching author articles: start={start}",
            flush=True,
        )

        data = fetch_page(start)
        pages_read += 1

        if first_page is None:
            first_page = data
            author = data.get("author")

            if (
                not isinstance(author, dict)
                or not author.get("name")
            ):
                raise RuntimeError(
                    "Author information is missing."
                )

            returned_id = author.get("author_id")

            if returned_id and returned_id != AUTHOR_ID:
                raise RuntimeError(
                    "The response belongs to another author."
                )

        articles = data.get("articles")

        if not isinstance(articles, list) or not articles:
            raise RuntimeError(
                "The response contains no article records."
            )

        for article in articles:
            citation_id, publication = normalize_article(
                article
            )

            if citation_id in publications:
                raise RuntimeError(
                    "Duplicate article across pages; "
                    "refusing partial data."
                )

            publications[citation_id] = publication

        following_start = next_offset(data, start)

        if following_start is None:
            break

        start = following_start

    else:
        raise RuntimeError(
            "Pagination limit reached; "
            "output was not published."
        )

    metrics = read_metrics(first_page)
    author_info = first_page["author"]

    result = {
        "scholar_id": AUTHOR_ID,
        "name": author_info["name"],
        "affiliation": author_info.get(
            "affiliations", ""
        ),
        "citedby": metrics["citations"],
        "updated": datetime.now(
            timezone.utc
        ).isoformat(),
        "source": "SerpApi Google Scholar Author API",
        "pages_read": pages_read,
        "publications": publications,
    }

    if "h_index" in metrics:
        result["hindex"] = metrics["h_index"]

    if "i10_index" in metrics:
        result["i10index"] = metrics["i10_index"]

    return result


def badge(count):
    return {
        "schemaVersion": 1,
        "label": "citations",
        "message": str(count),
    }


def write_results(author):
    documents = {
        "gs_data.json": author,
        "gs_data_shieldsio.json": badge(
            author["citedby"]
        ),
    }

    for citation_id, publication in (
        author["publications"].items()
    ):
        documents[
            f"{citation_id}_shieldsio.json"
        ] = badge(publication["num_citations"])

    # Serialize everything before writing output.
    serialized = {
        name: json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ) + "\n"
        for name, document in documents.items()
    }

    RESULTS_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    for name, content in serialized.items():
        destination = RESULTS_DIR / name
        temporary = destination.with_name(
            name + ".tmp"
        )

        try:
            temporary.write_text(
                content,
                encoding="utf-8",
            )
            temporary.replace(destination)
        finally:
            if temporary.exists():
                temporary.unlink()


def main():
    if not API_KEY:
        raise RuntimeError(
            "Missing SERPAPI_KEY environment variable."
        )

    if not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        AUTHOR_ID,
    ):
        raise RuntimeError(
            "Invalid GOOGLE_SCHOLAR_ID."
        )

    author = fetch_author()
    write_results(author)

    print(
        f"Author: {author['name']}",
        flush=True,
    )
    print(
        f"Total citations: {author['citedby']}",
        flush=True,
    )
    print(
        f"Publications: "
        f"{len(author['publications'])}",
        flush=True,
    )
    print(
        f"Pages read: {author['pages_read']}",
        flush=True,
    )
    print(
        f"Updated: {author['updated']}",
        flush=True,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Raw network exceptions can contain the API key.
        if isinstance(error, RuntimeError):
            message = str(error)

            if API_KEY:
                message = message.replace(
                    API_KEY, "[REDACTED]"
                )

            print(
                f"ERROR: {message}",
                file=sys.stderr,
            )
        else:
            print(
                f"ERROR: Update failed "
                f"({type(error).__name__}).",
                file=sys.stderr,
            )

        sys.exit(1)
