import unittest
from unittest.mock import Mock, patch

import requests

from scripts.update_publications import Crossref, build_old_data_map, normalise_publication


TITLE = "US stock prices and risk"
DOI = "10.1234/test"
WORK = {
    "type": "journal-article", "DOI": DOI, "title": ["U.S. stock prices and risk"],
    "author": [{"given": "Shun", "family": "Li"}, {"given": "Yang", "family": "Liu"}],
    "container-title": ["Markets &amp; Finance"], "volume": "9", "issue": "3",
    "article-number": "101",
}


def response(message):
    result = Mock(status_code=200)
    result.json.return_value = {"message": message}
    return result


@patch("scripts.update_publications.requests.get")
class PublicationMetadataTests(unittest.TestCase):
    def sync(self, previous=None, **fields):
        article = {"title": TITLE, "authors": "S Li, Y Liu", "year": "2026",
                   "publication": "Scholar journal", "cited_by": {"value": 7}, **fields}
        old = build_old_data_map([previous] if previous else [])
        return normalise_publication(article, old, [], [], [], 1, 1, Crossref())

    def test_search_checks_candidates_and_reuses_result(self, get):
        wrong = dict(WORK, DOI="10.1234/wrong", title=["Unrelated paper"])
        get.return_value = response({"items": [wrong, WORK]})
        paper = self.sync()
        self.assertEqual(paper["doi"], DOI)
        self.assertEqual(paper["crossref"]["authors"], ["Shun Li", "Yang Liu"])
        self.assertEqual(paper["crossref"]["journal"], "Markets & Finance")
        self.assertEqual(paper["crossref"]["pages"], "101")
        self.assertEqual(self.sync(paper), paper)
        get.assert_called_once()

    def test_ambiguous_or_mismatched_search_is_not_saved(self, get):
        wrong_author = dict(WORK, author=[{"given": "Sean", "family": "Ali"}])
        for hits in [[wrong_author], [WORK, dict(WORK, DOI="10.1234/other")]]:
            get.return_value = response({"items": hits})
            self.assertEqual(self.sync()["doi"], "")

    def test_doi_lookup_retries_partial_byline_and_adds_final_pages(self, get):
        online = dict(WORK, author=[WORK["author"][0], {"given": "Y.", "family": "Liu"}])
        for field in ("article-number", "issue", "volume"):
            online.pop(field)
        get.return_value = response(online)
        paper = self.sync(doi="https://doi.org/10.1234/TEST")
        self.assertTrue(get.call_args.args[0].endswith("/works/" + DOI))
        self.assertNotIn("authors", paper["crossref"])
        self.assertEqual(paper["authors"], "S Li, Y Liu")
        get.return_value = response(dict(WORK, page="10-16"))
        updated = self.sync(paper)
        self.assertEqual(updated["crossref"]["pages"], "10-16")
        self.assertEqual(updated["crossref"]["authors"][1], "Yang Liu")
        self.assertEqual(updated["crossref"]["issue"], "3")

    def test_failed_refresh_keeps_metadata_and_fresh_citations(self, get):
        previous = {"title": TITLE, "doi": DOI, "citations": 1,
                    "crossref": {"authors": ["Shun Li", "Yang Liu"], "journal": "Markets"}}
        get.side_effect = requests.Timeout()
        paper = self.sync(previous)
        self.assertEqual(paper["citations"], 7)
        self.assertEqual(paper["crossref"], previous["crossref"])
        self.assertEqual(paper["doi"], DOI)

    def test_rate_limit_stops_requests_for_this_run(self, get):
        get.return_value = Mock(status_code=429)
        get.return_value.raise_for_status.side_effect = requests.HTTPError()
        client = Crossref()
        for doi in [DOI, "10.1234/other"]:
            self.assertEqual(client.lookup(doi, TITLE, "S Li", {}), (doi, {}))
        get.assert_called_once()
