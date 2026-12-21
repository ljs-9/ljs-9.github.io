import unittest
from unittest.mock import Mock, patch

import requests

from scripts.update_publications import (
    Crossref, build_old_data_map, crossref_metadata, enrich_correspondence,
    normalise_publication, openalex_correspondents,
)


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


class CorrespondenceTests(unittest.TestCase):
    def setUp(self):
        self.names = ["Shun Li", "Yang Liu"]
        self.paper = {"title": TITLE, "doi": DOI, "crossref": {"authors": self.names}}
        self.work = {"doi": "https://doi.org/" + DOI, "authorships": [
            {"raw_author_name": "Yang Liu", "is_corresponding": True},
            {"raw_author_name": "Shun Li", "is_corresponding": False},
        ]}

    def test_match_by_name_and_allow_multiple_correspondents(self):
        self.assertEqual(openalex_correspondents(self.work, DOI, self.names), ["Yang Liu"])
        self.work["authorships"][1]["is_corresponding"] = True
        self.assertCountEqual(openalex_correspondents(self.work, DOI, self.names), self.names)

    def test_no_guess_for_ambiguous_or_unmarked_data(self):
        self.assertIsNone(openalex_correspondents(self.work, "10.1234/other", self.names))
        self.assertIsNone(openalex_correspondents(self.work, DOI, ["Shun Li"] * 2))
        self.assertIsNone(openalex_correspondents(self.work, DOI, ["Sean Li", "Yang Liu"]))
        self.work["authorships"][0]["is_corresponding"] = "false"
        self.assertIsNone(openalex_correspondents(self.work, DOI, self.names))
        self.work["authorships"][0]["is_corresponding"] = False
        self.assertEqual(openalex_correspondents(self.work, DOI, self.names), [])

    @patch("scripts.update_publications.requests.get")
    def test_crossref_role_takes_priority(self, get):
        first = dict(WORK["author"][0], role=[{"role": "author"}], sequence="first")
        last = dict(WORK["author"][1], role=[{"role": "corresponding-author"}])
        metadata = crossref_metadata(dict(WORK, author=[first, last]), {}, "S Li, Y Liu")
        self.assertEqual(metadata["corresponding_authors"], ["Yang Liu"])
        enrich_correspondence([dict(self.paper, crossref=metadata)], {})
        get.assert_not_called()

    @patch("scripts.update_publications.requests.get")
    def test_reuse_verified_flags_and_keep_on_failure(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = self.work
        old = dict(self.paper)
        enrich_correspondence([old], {})
        self.assertTrue(get.call_args.args[0].endswith("/works/doi:" + DOI))
        self.assertEqual(old["openalex"]["corresponding_authors"], ["Yang Liu"])
        cache = build_old_data_map([old])
        enrich_correspondence([self.paper], cache)
        get.assert_called_once()
        old["openalex"]["refresh_after"] = "2020-01-01"
        get.side_effect = requests.Timeout()
        current = dict(self.paper)
        current.pop("openalex")
        enrich_correspondence([current], cache)
        self.assertEqual(current["openalex"], old["openalex"])
        self.assertEqual(get.call_count, 2)

    @patch("scripts.update_publications.requests.get")
    def test_rate_limit_keeps_unprocessed_cache(self, get):
        get.return_value = Mock(status_code=429)
        get.return_value.raise_for_status.side_effect = requests.HTTPError()
        next_paper = dict(self.paper, title="Another title", doi="10.1234/another")
        stored = {"corresponding_authors": ["Shun Li"]}
        enrich_correspondence([self.paper, next_paper],
                              build_old_data_map([dict(next_paper, openalex=stored)]))
        self.assertNotIn("openalex", self.paper)
        self.assertEqual(next_paper["openalex"], stored)
        get.assert_called_once()
