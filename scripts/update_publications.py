import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import unescape
from urllib.parse import quote

import requests


# =========================
# Basic configuration
# =========================

PROFILE_PATH = "data/profile.json"
API_KEY = os.getenv("SERPAPI_KEY")
OUTPUT_PATH = "data/publications.json"
TEMP_PATH = "data/publications.tmp.json"
METRICS_PATH = "data/scholar-metrics.json"
METRICS_TEMP_PATH = "data/scholar-metrics.tmp.json"
PAPERS_DIR = "papers"
PUBLICATION_IMAGES_DIR = "images/publications"
PUBLICATION_ATTACHMENTS_DIR = "attachments/publications"
PUBLICATION_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"}

# The threshold controls how strict the PDF-title matching is.
# 0.72 is usually suitable when PDF filenames are meaningful but not identical to paper titles.
PDF_MATCH_THRESHOLD = 0.72
IMAGE_MATCH_THRESHOLD = 0.72
ATTACHMENT_MATCH_THRESHOLD = 0.72


# =========================
# Utility functions
# =========================

def load_profile(path: str = PROFILE_PATH) -> dict:
    """
    Load site profile metadata.

    The Google Scholar author id is kept in data/profile.json so personal
    profile changes can be made in one place.
    """
    if not os.path.exists(path):
        return {}

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        return data if isinstance(data, dict) else {}

    except Exception as e:
        print(f"⚠️ Failed to load profile metadata: {e}")
        return {}


def get_google_scholar_id(profile: dict) -> str:
    """
    Resolve the Google Scholar author id from profile.json.
    """
    scholar_id = str(profile.get("googleScholarId", "")).strip()

    if scholar_id:
        return scholar_id

    raise ValueError("❌ Missing googleScholarId in data/profile.json.")


def build_serpapi_url(scholar_id: str) -> str:
    """
    Keep credentials out of the endpoint string and public error messages.
    """
    return "https://serpapi.com/search.json"


def load_existing_publications(path: str) -> list:
    """
    Load existing publications from JSON.

    Existing data is used as a fallback so that manually maintained fields
    such as pages, DOI, scholar links, or PDF paths can be preserved.
    """
    if not os.path.exists(path):
        return []

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, list):
            return data

        print("⚠️ Existing publications.json is not a list. It will not be used as cache.")
        return []

    except Exception as e:
        print(f"⚠️ Failed to load existing publications.json: {e}")
        return []


def normalise_title_key(title: str) -> str:
    """
    Create a stable matching key for publication titles.

    This removes punctuation, case differences, and spacing differences.
    """
    title = str(title).lower().strip()
    title = title.replace("–", "-").replace("—", "-")
    title = re.sub(r"[^a-z0-9\s]", " ", title)
    title = re.sub(r"\s+", " ", title)
    return title.strip()


def normalise_filename_key(filename: str) -> str:
    """
    Convert a PDF filename into a matching key.

    Example:
    'geopolitical-risk-us-stock-market-volatility.pdf'
    becomes
    'geopolitical risk us stock market volatility'
    """
    name = os.path.splitext(os.path.basename(filename))[0]
    name = name.lower().strip()
    name = name.replace("_", " ").replace("-", " ")
    name = re.sub(r"[^a-z0-9\s]", " ", name)
    name = re.sub(r"\s+", " ", name)
    return name.strip()


def build_old_data_map(old_publications: list) -> dict:
    """
    Build a title-based cache for DOI, PDF, image, attachment, pages, and scholar metadata.
    """
    old_data = {}

    for pub in old_publications:
        title = str(pub.get("title", "")).strip()
        key = normalise_title_key(title)

        if key:
            old_data[key] = pub

    return old_data


def normalise_local_pdf_path(pdf: str) -> str:
    """
    Normalise local PDF paths.

    If the user writes only 'paper-name.pdf', this function converts it to
    'papers/paper-name.pdf'. If the path already starts with 'papers/',
    './', '/', 'http://', or 'https://', it is kept unchanged.
    """
    if not pdf:
        return ""

    pdf = str(pdf).strip()

    if not pdf:
        return ""

    if (
        pdf.startswith("http://")
        or pdf.startswith("https://")
        or pdf.startswith("./")
        or pdf.startswith("/")
        or pdf.startswith("papers/")
    ):
        return pdf

    if pdf.lower().endswith(".pdf"):
        return f"papers/{pdf}"

    return pdf


def normalise_local_image_path(image: str) -> str:
    """
    Normalise local publication image paths.

    Uploaded publication images live in images/publications/. If only a
    filename is stored, this function expands it to that folder.
    """
    if not image:
        return ""

    image = str(image).strip()

    if not image:
        return ""

    if (
        image.startswith("http://")
        or image.startswith("https://")
        or image.startswith("./")
        or image.startswith("/")
        or image.startswith("images/")
    ):
        return image

    extension = os.path.splitext(image)[1].lower()

    if extension in PUBLICATION_IMAGE_EXTENSIONS:
        return f"{PUBLICATION_IMAGES_DIR}/{image}"

    return image


def normalise_local_attachment_path(file_path: str) -> str:
    """
    Normalise local publication attachment paths.

    Uploaded attachment files live in attachments/publications/. If only a
    filename is stored, this function expands it to that folder.
    """
    if not file_path:
        return ""

    file_path = str(file_path).strip()

    if not file_path:
        return ""

    if (
        file_path.startswith("http://")
        or file_path.startswith("https://")
        or file_path.startswith("./")
        or file_path.startswith("/")
        or file_path.startswith("attachments/")
    ):
        return file_path

    return f"{PUBLICATION_ATTACHMENTS_DIR}/{file_path}"


def normalise_attachment_item(attachment, index: int = 0, total: int = 1) -> dict:
    """
    Convert a string or object attachment into the website JSON format.
    """
    if isinstance(attachment, str):
        file_path = normalise_local_attachment_path(attachment)
        label = f"Supplementary {index + 1}" if total > 1 else "Supplementary"
    elif isinstance(attachment, dict):
        file_path = normalise_local_attachment_path(
            attachment.get("file")
            or attachment.get("path")
            or attachment.get("url")
            or attachment.get("href")
            or ""
        )
        label = str(
            attachment.get("label")
            or attachment.get("name")
            or attachment.get("title")
            or ""
        ).strip()
    else:
        return {}

    if not file_path:
        return {}

    if not label:
        label = f"Supplementary {index + 1}" if total > 1 else "Supplementary"

    return {
        "label": label,
        "file": file_path,
    }


def normalise_attachments(raw_attachments) -> list:
    """
    Normalise a publication's existing attachments.
    """
    if not raw_attachments:
        return []

    attachments = raw_attachments if isinstance(raw_attachments, list) else [raw_attachments]
    normalised = []

    for index, attachment in enumerate(attachments):
        item = normalise_attachment_item(attachment, index, len(attachments))

        if item:
            normalised.append(item)

    return normalised


def scan_papers_folder(papers_dir: str = PAPERS_DIR) -> list:
    """
    Scan the papers folder and return all PDF files.

    Returned format:
    [
        {
            "filename": "paper.pdf",
            "path": "papers/paper.pdf",
            "key": "paper"
        }
    ]
    """
    if not os.path.isdir(papers_dir):
        print(f"⚠️ Papers folder not found: {papers_dir}")
        return []

    pdf_files = []

    for filename in os.listdir(papers_dir):
        if filename.lower().endswith(".pdf"):
            path = f"{papers_dir}/{filename}"
            pdf_files.append({
                "filename": filename,
                "path": path,
                "key": normalise_filename_key(filename),
            })

    print(f"✅ Found {len(pdf_files)} PDF file(s) in {papers_dir}/.")
    return pdf_files


def scan_publication_images_folder(images_dir: str = PUBLICATION_IMAGES_DIR) -> list:
    """
    Scan the local uploaded publication-image folder.

    The folder is created if it does not already exist. Images are matched to
    publication titles by filename, so a file named after the paper title works
    best.
    """
    os.makedirs(images_dir, exist_ok=True)

    image_files = []

    for filename in os.listdir(images_dir):
        extension = os.path.splitext(filename)[1].lower()

        if extension in PUBLICATION_IMAGE_EXTENSIONS and filename != "default.svg":
            path = f"{images_dir}/{filename}"
            image_files.append({
                "filename": filename,
                "path": path,
                "key": normalise_filename_key(filename),
            })

    print(f"✅ Found {len(image_files)} publication image file(s) in {images_dir}/.")
    return image_files


def make_attachment_label(filename: str) -> str:
    """
    Create a website label for an attachment.
    """
    return "Supplementary"


def scan_publication_attachments_folder(attachments_dir: str = PUBLICATION_ATTACHMENTS_DIR) -> list:
    """
    Scan the local uploaded publication-attachment folder.

    The folder is created if it does not already exist. Hidden files and this
    folder's README are ignored.
    """
    os.makedirs(attachments_dir, exist_ok=True)

    attachment_files = []

    for filename in os.listdir(attachments_dir):
        path = os.path.join(attachments_dir, filename)

        if (
            filename.startswith(".")
            or filename.lower() == "readme.md"
            or not os.path.isfile(path)
        ):
            continue

        attachment_files.append({
            "filename": filename,
            "path": f"{attachments_dir}/{filename}",
            "key": normalise_filename_key(filename),
            "label": make_attachment_label(filename),
        })

    print(f"✅ Found {len(attachment_files)} publication attachment file(s) in {attachments_dir}/.")
    return attachment_files


def similarity(a: str, b: str) -> float:
    """
    Calculate text similarity between two normalised strings.
    """
    if not a or not b:
        return 0.0

    return SequenceMatcher(None, a, b).ratio()


def find_matching_pdf(title: str, pdf_files: list) -> str:
    """
    Find the most likely PDF file for a publication title.

    Matching is based on:
    1. Exact containment after normalisation;
    2. Fuzzy similarity score.
    """
    title_key = normalise_title_key(title)

    if not title_key or not pdf_files:
        return ""

    best_path = ""
    best_score = 0.0

    for pdf in pdf_files:
        pdf_key = pdf.get("key", "")
        pdf_path = pdf.get("path", "")

        if not pdf_key:
            continue

        # Strong match: filename key contains title key or title key contains filename key.
        if pdf_key in title_key or title_key in pdf_key:
            print(f"📎 Exact PDF match for '{title}': {pdf_path}")
            return pdf_path

        score = similarity(title_key, pdf_key)

        if score > best_score:
            best_score = score
            best_path = pdf_path

    if best_score >= PDF_MATCH_THRESHOLD:
        print(f"📎 Fuzzy PDF match for '{title}': {best_path} | score={best_score:.2f}")
        return best_path

    print(f"⚠️ No PDF match for '{title}'. Best score={best_score:.2f}")
    return ""


def find_matching_image(title: str, image_files: list) -> str:
    """
    Find the most likely locally uploaded image for a publication title.

    Matching is intentionally local-only: publication images should be uploaded
    to images/publications/ rather than fetched from Google Scholar or remote
    pages.
    """
    title_key = normalise_title_key(title)

    if not title_key or not image_files:
        return ""

    best_path = ""
    best_score = 0.0

    for image in image_files:
        image_key = image.get("key", "")
        image_path = image.get("path", "")

        if not image_key:
            continue

        if image_key in title_key or title_key in image_key:
            print(f"🖼️ Exact image match for '{title}': {image_path}")
            return image_path

        score = similarity(title_key, image_key)

        if score > best_score:
            best_score = score
            best_path = image_path

    if best_score >= IMAGE_MATCH_THRESHOLD:
        print(f"🖼️ Fuzzy image match for '{title}': {best_path} | score={best_score:.2f}")
        return best_path

    print(f"⚠️ No image match for '{title}'. Best score={best_score:.2f}")
    return ""


def find_matching_attachments(title: str, attachment_files: list) -> list:
    """
    Find locally uploaded attachments for a publication title.

    Multiple exact filename matches are allowed. If there are no exact matches,
    a single high-confidence fuzzy match is used.
    """
    title_key = normalise_title_key(title)

    if not title_key or not attachment_files:
        return []

    exact_matches = []
    best_attachment = None
    best_score = 0.0

    for attachment in attachment_files:
        attachment_key = attachment.get("key", "")

        if not attachment_key:
            continue

        is_exact_match = (
            title_key in attachment_key
            or (len(attachment_key) >= 18 and attachment_key in title_key)
        )

        if is_exact_match:
            exact_matches.append({
                "label": attachment.get("label", "Supplementary"),
                "file": attachment.get("path", ""),
            })
            continue

        score = similarity(title_key, attachment_key)

        if score > best_score:
            best_score = score
            best_attachment = attachment

    if exact_matches:
        print(f"📎 Found {len(exact_matches)} attachment(s) for '{title}'.")
        return exact_matches

    if best_attachment and best_score >= ATTACHMENT_MATCH_THRESHOLD:
        print(
            f"📎 Fuzzy attachment match for '{title}': "
            f"{best_attachment.get('path', '')} | score={best_score:.2f}"
        )
        return [{
            "label": best_attachment.get("label", "Supplementary"),
            "file": best_attachment.get("path", ""),
        }]

    print(f"⚠️ No attachment match for '{title}'. Best score={best_score:.2f}")
    return []


def normalise_doi(value) -> str:
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", str(value or "").strip().lower())
    return doi if re.fullmatch(r"10\.\d{4,9}/\S+", doi) else ""


def crossref_text(value) -> str:
    """Crossref titles can contain XML markup, HTML entities or lists of translations."""
    if isinstance(value, list):
        value = value[0] if value else ""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    return " ".join(unescape(re.sub(r"<[^>]+>", "", str(value))).split())


def match_key(value) -> str:
    # Treat "US" and "U.S." alike, without discarding non-Latin titles.
    return "".join(c for c in crossref_text(value).casefold() if c.isalnum())


def matching_work(item: dict, title: str, first_author: str) -> bool:
    if not isinstance(item, dict) or not normalise_doi(item.get("DOI")):
        return False
    if item.get("type") != "journal-article":
        return False
    found = match_key(item.get("title"))
    if not found or match_key(title) not in (found, found + match_key(item.get("subtitle"))):
        return False

    if not first_author:
        return True
    authors = item.get("author")
    if not isinstance(authors, list) or not authors or not isinstance(authors[0], dict):
        return False
    first = authors[0]
    family = crossref_text(first.get("family"))
    given = match_key(first.get("given"))
    name = match_key(first_author)
    if not family:
        return name == match_key(first.get("name"))
    surname = " ".join(first_author.split()[-len(family.split()):])
    return match_key(surname) == match_key(family) and (not given or name.startswith(given[0]))


def crossref_authors(authors) -> list:
    """Only use a complete ordered byline. Do not guess names from initials."""
    if not isinstance(authors, list):
        return []
    names = []
    for author in authors:
        if not isinstance(author, dict):
            return []
        given = crossref_text(author.get("given"))
        family = crossref_text(author.get("family"))
        if given and family:
            if not any(len(word) > 1 for word in re.findall(r"[^\W\d_]+", given)):
                return []
            names.append(f"{given} {family}")
        elif crossref_text(author.get("name")):
            names.append(crossref_text(author["name"]))
        else:
            return []
    return names


def crossref_metadata(work: dict, cached: dict, scholar_authors: str) -> dict:
    """Keep the last good fields if a later deposit is incomplete."""
    names = crossref_authors(work.get("author"))
    listed = [name for name in scholar_authors.split(",") if match_key(name)]
    if len(names) < max(len(listed), len(cached.get("authors", []))):
        names = []
    fields = {
        "authors": names,
        "journal": crossref_text(work.get("container-title")),
        "volume": crossref_text(work.get("volume")),
        "issue": crossref_text(work.get("issue")),
        "pages": crossref_text(work.get("page")) or crossref_text(work.get("article-number")),
    }
    metadata = dict(cached)
    metadata.update({key: value for key, value in fields.items() if value})
    if names:
        # An ordinary author role or sequence="first" says nothing about correspondence.
        corresponding = []
        for name, author in zip(names, work["author"]):
            roles = author.get("role")
            if isinstance(roles, list) and any(
                isinstance(role, dict) and role.get("role") == "corresponding-author"
                for role in roles
            ):
                corresponding.append(name)
        metadata.pop("corresponding_authors", None)
        if corresponding and all(names.count(name) == 1 for name in corresponding):
            metadata["corresponding_authors"] = corresponding
    if fields["authors"] and fields["journal"]:
        # Recheck online-first articles more often as volumes and pages are assigned.
        days = 90 if metadata.get("volume") and metadata.get("pages") else 7
        refresh = datetime.now(timezone.utc).date() + timedelta(days=days)
        metadata["refresh_after"] = refresh.isoformat()
    return metadata


class Crossref:
    """Bound optional lookups so an outage cannot consume the Scholar job's time budget."""

    def __init__(self):
        self.deadline = time.monotonic() + 120
        self.next_request = 0

    def lookup(self, doi: str, title: str, authors: str, cached: dict) -> tuple[str, dict]:
        today = datetime.now(timezone.utc).date().isoformat()
        refresh_after = str(cached.get("refresh_after") or "")
        if doi and cached.get("authors") and cached.get("journal") and refresh_after > today:
            return doi, cached
        if not title or time.monotonic() >= self.deadline:
            return doi, cached

        first = authors.split(",")[0].strip()
        url = "https://api.crossref.org/works"
        params = {}
        if doi:
            url += "/" + quote(doi, safe="/")
        else:
            params = {"query.bibliographic": title, "rows": 5}
            if first:
                params["query.author"] = first

        try:
            time.sleep(max(0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + 1.1
            response = requests.get(
                url, params=params, timeout=10,
                headers={"User-Agent": "ljs-9.github.io/1.0 (+https://ljs-9.github.io/publications.html)"},
            )
            if response.status_code in (403, 429):
                self.deadline = 0
            response.raise_for_status()
            message = response.json()["message"]
            items = [message] if doi else message["items"]
            # Search results already include work metadata. Never trust rank alone.
            matches = {
                normalise_doi(item["DOI"]): item for item in items
                if matching_work(item, title, first)
            }
            if len(matches) != 1 or (doi and doi not in matches):
                print(f"No unambiguous Crossref match for {title}. Keeping existing data.")
                return doi, cached
            found, work = matches.popitem()
            return found, crossref_metadata(work, cached, authors)
        except (requests.RequestException, KeyError, TypeError, ValueError) as error:
            print(f"Crossref unavailable for {title} ({type(error).__name__}). Will retry next sync.")
            return doi, cached


def openalex_correspondents(work: dict, doi: str, names: list) -> list | None:
    """Use explicit flags only when the DOI and the complete byline agree."""
    if not isinstance(work, dict) or normalise_doi(work.get("doi")) != doi:
        return None
    rows = work.get("authorships")
    if not isinstance(rows, list) or len(rows) != len(names):
        return None
    by_name = {match_key(name): name for name in names}
    if "" in by_name or len(by_name) != len(names):
        return None
    corresponding = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("is_corresponding"), bool):
            return None
        # Use the name printed on this work, not the author's global profile name.
        name = by_name.pop(match_key(row.get("raw_author_name")), None)
        if not name:
            return None
        if row.get("is_corresponding") is True:
            corresponding.append(name)
    return corresponding


def enrich_correspondence(publications: list, old_data: dict) -> None:
    """Supplement missing Crossref roles independently of Scholar citation updates."""
    today = datetime.now(timezone.utc).date()
    deadline = time.monotonic() + 60
    next_request = 0
    for pub in publications:
        metadata = pub.get("crossref", {})
        doi, names = pub.get("doi"), metadata.get("authors")
        if not doi or not names or metadata.get("corresponding_authors"):
            continue

        previous = old_data.get(normalise_title_key(pub["title"]), {})
        cached = previous.get("openalex")
        if (isinstance(cached, dict) and normalise_doi(previous.get("doi")) == doi
                and previous.get("crossref", {}).get("authors") == names):
            pub["openalex"] = cached
            if str(cached.get("refresh_after") or "") > today.isoformat():
                continue

        if time.monotonic() >= deadline:
            continue
        try:
            time.sleep(max(0, next_request - time.monotonic()))
            next_request = time.monotonic() + 1.1
            response = requests.get(
                "https://api.openalex.org/works/doi:" + quote(doi, safe="/"),
                params={"select": "doi,authorships"}, timeout=8,
                headers={"User-Agent": "ljs-9.github.io/1.0 (+https://ljs-9.github.io/publications.html)"},
            )
            if response.status_code in (401, 403, 429):
                deadline = 0
            response.raise_for_status()
            corresponding = openalex_correspondents(response.json(), doi, names)
            if corresponding is None:
                continue
            pub["openalex"] = {
                "corresponding_authors": corresponding,
                "refresh_after": (today + timedelta(days=90 if corresponding else 7)).isoformat(),
            }
        except (requests.RequestException, ValueError) as error:
            print(f"OpenAlex unavailable for {doi} ({type(error).__name__}). Will retry next sync.")


def fetch_scholar_data_from_serpapi(scholar_id: str) -> dict:
    """
    Fetch publications and author citation metrics in one SerpAPI request.

    If SerpAPI returns zero articles, stop the workflow and keep the existing
    publications.json unchanged.
    """
    if not API_KEY:
        raise ValueError("❌ Missing SERPAPI_KEY. Please add it as a GitHub Secret.")

    print(f"Fetching publications from SerpAPI for Google Scholar id: {scholar_id}")

    try:
        response = requests.get(
            build_serpapi_url(scholar_id),
            params={
                "engine": "google_scholar_author",
                "author_id": scholar_id,
                "hl": "en",
                "api_key": API_KEY,
            },
            timeout=30,
        )
    except requests.RequestException:
        raise RuntimeError("❌ SerpAPI request failed. Existing data will be kept unchanged.") from None

    if response.status_code != 200:
        raise RuntimeError(
            f"❌ SerpAPI request failed with HTTP {response.status_code}. Existing data will be kept unchanged."
        )

    try:
        data = response.json()
    except ValueError:
        raise RuntimeError("❌ SerpAPI returned invalid JSON. Existing data will be kept unchanged.") from None

    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError("❌ SerpAPI returned an error. Existing data will be kept unchanged.")

    articles = data.get("articles", [])

    if not isinstance(articles, list):
        raise RuntimeError("❌ SerpAPI returned an invalid articles field.")

    if len(articles) == 0:
        raise RuntimeError(
            "❌ SerpAPI returned zero articles. Existing publications.json will be kept unchanged."
        )

    print(f"✅ Fetched {len(articles)} articles from SerpAPI.")
    return data


def parse_citation_count(value) -> int:
    """Accept nonnegative integers and Scholar's formatted integer strings."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("Invalid citation count.")
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+", text):
        raise ValueError("Invalid citation count.")
    return int(text.replace(",", ""))


def normalise_scholar_metrics(data: dict, scholar_id: str) -> dict:
    """Read true citation years and the author's all-time total from Scholar."""
    if not isinstance(data, dict) or not isinstance(data.get("cited_by"), dict):
        raise ValueError("No author citation metrics were returned.")
    cited_by = data["cited_by"]
    table = cited_by.get("table")
    if not isinstance(table, list):
        raise ValueError("No author citation totals were returned.")

    totals = []
    for row in table:
        if isinstance(row, dict) and "citations" in row:
            if not isinstance(row["citations"], dict) or "all" not in row["citations"]:
                raise ValueError("Invalid author citation total.")
            totals.append(parse_citation_count(row["citations"]["all"]))
    if len(totals) != 1:
        raise ValueError("Missing or duplicate author citation total.")
    total_citations = totals[0]

    graph = cited_by.get("graph")
    if not isinstance(graph, list) or (not graph and total_citations > 0):
        raise ValueError("No yearly citation graph was returned.")
    yearly = {}
    for point in graph:
        if not isinstance(point, dict):
            raise ValueError("Invalid yearly citation graph entry.")
        year = str(point.get("year", "")).strip()
        if not re.fullmatch(r"[1-9][0-9]{3}", year):
            raise ValueError("Invalid year in citation graph.")
        year = int(year)
        if not 1900 <= year <= 2100:
            raise ValueError("Invalid year in citation graph.")
        if year in yearly:
            raise ValueError("Duplicate year in citation graph.")
        yearly[year] = parse_citation_count(point.get("citations"))

    return {
        "source": "Google Scholar",
        "source_url": f"https://scholar.google.com/citations?user={quote(scholar_id, safe='')}&hl=en",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "total_citations": total_citations,
        "citations_by_year": [
            {"year": year, "citations": yearly[year]} for year in sorted(yearly)
        ],
    }


def save_scholar_metrics_safely(data: dict, scholar_id: str, output_path: str, temp_path: str) -> bool:
    """Replace the complete metrics snapshot only after all fields validate."""
    try:
        metrics = normalise_scholar_metrics(data, scholar_id)
    except ValueError as error:
        print(f"⚠️ {error} Existing scholar-metrics.json will be kept unchanged.")
        return False

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(temp_path, output_path)
    print("✅ Updated Google Scholar yearly citations and total citation count.")
    return True


def normalise_publication(
    pub: dict,
    old_data: dict,
    pdf_files: list,
    image_files: list,
    attachment_files: list,
    index: int,
    total: int,
    crossref: Crossref,
) -> dict:
    """
    Convert SerpAPI publication data into the website JSON format.

    Important:
    - The local PDF path is automatically matched from the papers/ folder.
    - The local image path is automatically matched from images/publications/.
    - Local attachments are automatically matched from attachments/publications/.
    - If automatic matching fails, existing PDF path is preserved.
    - The Google Scholar link is stored in the 'scholar' field.
    - The 'pdf' field is reserved only for local or direct PDF links.
    """
    title = str(pub.get("title", "")).strip()
    authors = str(pub.get("authors", "")).strip()
    year = str(pub.get("year", "")).strip()
    journal = str(pub.get("publication", "")).strip()
    citations = pub.get("cited_by", {}).get("value", 0)
    scholar_link = str(pub.get("link", "")).strip()

    if citations is None:
        citations = 0

    title_key = normalise_title_key(title)
    old_pub = old_data.get(title_key, {})

    old_doi = normalise_doi(old_pub.get("doi"))
    old_pdf = normalise_local_pdf_path(str(old_pub.get("pdf", "")).strip())
    old_scholar = str(old_pub.get("scholar", "")).strip()
    old_pages = str(old_pub.get("pages", "")).strip()
    old_image = normalise_local_image_path(str(old_pub.get("image", "")).strip())
    old_attachments = normalise_attachments(
        old_pub.get("attachments") or old_pub.get("attachment")
    )

    matched_pdf = find_matching_pdf(title, pdf_files)
    pdf_path = matched_pdf or old_pdf
    matched_image = find_matching_image(title, image_files)
    image_path = matched_image or old_image
    matched_attachments = find_matching_attachments(title, attachment_files)
    attachments = matched_attachments or old_attachments

    doi = normalise_doi(pub.get("doi")) or old_doi
    cached = old_pub.get("crossref") if doi and doi == old_doi else None
    print(f"[{index}/{total}] {title}")
    doi, metadata = crossref.lookup(doi, title, authors, cached if isinstance(cached, dict) else {})

    return {
        "title": title,
        "authors": authors,
        "year": year,
        "journal": journal,
        "pages": old_pages,
        "citations": citations,
        "doi": doi,
        **({"crossref": metadata} if metadata else {}),
        "pdf": pdf_path,
        "image": image_path,
        "attachments": attachments,
        "scholar": scholar_link or old_scholar,
    }


def save_publications_safely(publications: list, output_path: str, temp_path: str) -> None:
    """
    Save publications atomically.

    The script never overwrites publications.json with empty data.
    """
    if not isinstance(publications, list) or len(publications) == 0:
        raise RuntimeError(
            "❌ No valid publications generated. Existing publications.json will be kept unchanged."
        )

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(publications, f, ensure_ascii=False, indent=2)

    os.replace(temp_path, output_path)

    print(f"\n✅ Updated {len(publications)} publications.")
    print(f"Last updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")


# =========================
# Main process
# =========================

def main():
    profile = load_profile(PROFILE_PATH)
    scholar_id = get_google_scholar_id(profile)

    old_publications = load_existing_publications(OUTPUT_PATH)
    old_data = build_old_data_map(old_publications)

    pdf_files = scan_papers_folder(PAPERS_DIR)
    image_files = scan_publication_images_folder(PUBLICATION_IMAGES_DIR)
    attachment_files = scan_publication_attachments_folder(PUBLICATION_ATTACHMENTS_DIR)
    scholar_data = fetch_scholar_data_from_serpapi(scholar_id)
    articles = scholar_data["articles"]

    publications = []
    crossref = Crossref()

    for i, pub in enumerate(articles, start=1):
        normalised = normalise_publication(
            pub=pub,
            old_data=old_data,
            pdf_files=pdf_files,
            image_files=image_files,
            attachment_files=attachment_files,
            index=i,
            total=len(articles),
            crossref=crossref,
        )

        if normalised["title"]:
            publications.append(normalised)

    enrich_correspondence(publications, old_data)
    save_publications_safely(publications, OUTPUT_PATH, TEMP_PATH)
    save_scholar_metrics_safely(scholar_data, scholar_id, METRICS_PATH, METRICS_TEMP_PATH)


if __name__ == "__main__":
    main()
