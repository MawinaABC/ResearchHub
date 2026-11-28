from __future__ import annotations

import datetime as dt
import unittest

from bot.config import Settings
from bot.models import Paper, SearchFilters, SearchResponse, SortMode, SourceId
from bot.services.aggregator import ResearchAggregator, parse_inline_modifiers
from bot.services.providers.arxiv import ArxivProvider
from bot.services.providers.base import (
    clean_text,
    detect_is_review,
    normalize_doi,
    reconstruct_openalex_abstract,
    title_fingerprint,
)
from bot.services.providers.crossref import CrossrefProvider
from bot.services.providers.europepmc import EuropePMCProvider
from bot.services.providers.openalex import OpenAlexProvider
from bot.services.translator import has_cyrillic
from bot.state import BotStateStore
from bot.handlers.search import parse_year_range_input
from bot.ui.formatters import format_filters_panel, format_paper_detail, format_search_page
from bot.ui.keyboards import (
    build_filters_keyboard,
    build_paper_detail_keyboard,
    build_search_results_keyboard,
)


class TestMetadataAndProviders(unittest.TestCase):
    def test_normalize_doi(self) -> None:
        self.assertEqual(
            normalize_doi("https://doi.org/10.1038/S41586-021-03819-2"),
            "10.1038/s41586-021-03819-2",
        )
        self.assertEqual(normalize_doi("DOI:10.1145/12345.6789"), "10.1145/12345.6789")
        self.assertIsNone(normalize_doi(""))
        self.assertIsNone(normalize_doi("invalid"))

    def test_clean_jats_abstract(self) -> None:
        raw = "<jats:title>Abstract</jats:title><jats:p>Transformers &amp; attention mechanisms improve NLP.</jats:p>"
        self.assertEqual(
            clean_text(raw),
            "Transformers & attention mechanisms improve NLP.",
        )

    def test_reconstruct_openalex_inverted_index(self) -> None:
        inv = {
            "Quantum": [0],
            "computing": [1, 4],
            "accelerates": [2],
            "molecular": [3],
        }
        self.assertEqual(
            reconstruct_openalex_abstract(inv),
            "Quantum computing accelerates molecular computing",
        )

    def test_detect_is_review(self) -> None:
        self.assertTrue(detect_is_review("Retrieval-Augmented Generation for LLMs: A Survey"))
        self.assertTrue(detect_is_review("Deep Learning in Cardiology", ["Review"]))
        self.assertTrue(detect_is_review("Систематический обзор методов лечения"))
        self.assertFalse(detect_is_review("Attention Is All You Need", ["journal-article"]))

    def test_arxiv_xml_parsing_new_and_legacy_ids(self) -> None:
        xml_sample = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry>
            <id>http://arxiv.org/abs/1706.03762v7</id>
            <published>2017-06-12T17:57:34Z</published>
            <title>Attention Is All You Need</title>
            <summary>The dominant sequence transduction models are based on complex recurrent networks.</summary>
            <author><name>Ashish Vaswani</name></author>
            <arxiv:primary_category term="cs.CL"/>
          </entry>
          <entry>
            <id>http://arxiv.org/abs/hep-th/9711200v3</id>
            <published>1997-11-27T00:00:00Z</published>
            <title>The Large N Limit of Superconformal Field Theories: A Review</title>
            <summary>Classic foundational paper.</summary>
            <author><name>Juan Maldacena</name></author>
          </entry>
        </feed>
        """
        provider = ArxivProvider(user_agent="TestAgent/1.0")
        papers = provider._parse_feed(xml_sample)
        self.assertEqual(len(papers), 2)
        self.assertEqual(papers[0].arxiv_id, "1706.03762")
        self.assertEqual(papers[0].pdf_url, "https://arxiv.org/pdf/1706.03762.pdf")
        self.assertEqual(papers[0].year, 2017)
        self.assertFalse(papers[0].is_review)

        self.assertEqual(papers[1].arxiv_id, "hep-th/9711200")
        self.assertEqual(papers[1].pdf_url, "https://arxiv.org/pdf/hep-th/9711200.pdf")
        self.assertTrue(papers[1].is_review)

    def test_crossref_skips_similarity_checking_links(self) -> None:
        provider = CrossrefProvider(user_agent="TestAgent/1.0")
        gated_links = [
            {
                "URL": "https://publisher.example.com/article.pdf",
                "content-type": "application/pdf",
                "intended-application": "similarity-checking",
            }
        ]
        self.assertIsNone(provider._extract_open_pdf(gated_links))

        oa_links = [
            {
                "URL": "https://www.mdpi.com/1424-8220/24/1/10/pdf",
                "content-type": "application/pdf",
                "intended-application": "vor",
            }
        ]
        self.assertEqual(
            provider._extract_open_pdf(oa_links),
            "https://www.mdpi.com/1424-8220/24/1/10/pdf",
        )

    def test_openalex_and_epmc_parsing(self) -> None:
        oa = OpenAlexProvider(user_agent="TestAgent/1.0")
        oa_paper = oa._parse_work(
            {
                "id": "https://openalex.org/W12345",
                "doi": "https://doi.org/10.1000/xyz123",
                "display_name": "Graph Neural Networks: A Comprehensive Survey",
                "publication_year": 2023,
                "cited_by_count": 320,
                "type": "article",
                "best_oa_location": {
                    "pdf_url": "https://arxiv.org/pdf/2301.00001v2.pdf",
                    "source": {"display_name": "IEEE TPAMI"},
                },
                "authorships": [{"author": {"display_name": "Jane Doe"}}],
                "abstract_inverted_index": {"Graph": [0], "neural": [1], "networks": [2]},
            },
            rank=0,
        )
        assert oa_paper is not None
        self.assertEqual(oa_paper.openalex_id, "W12345")
        self.assertEqual(oa_paper.arxiv_id, "2301.00001")
        self.assertEqual(oa_paper.citations, 320)
        self.assertTrue(oa_paper.is_review)

        epmc = EuropePMCProvider(user_agent="TestAgent/1.0")
        epmc_paper = epmc._parse_item(
            {
                "title": "Sleep consolidation of human memory.",
                "pubYear": "2024",
                "citedByCount": 45,
                "pmcid": "PMC9999999",
                "isOpenAccess": "Y",
                "authorString": "Smith J, Brown A.",
                "journalTitle": "Nature Neuroscience",
                "abstractText": "Sleep strengthens memory traces.",
                "pubTypeList": {"pubType": ["research-article"]},
            },
            rank=1,
        )
        assert epmc_paper is not None
        self.assertEqual(epmc_paper.year, 2024)
        self.assertIsNotNone(epmc_paper.pdf_url)
        self.assertIn("PMC9999999", epmc_paper.pdf_url or "")


class TestAggregatorAndHybridFilters(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(telegram_bot_token="test_token")
        self.agg = ResearchAggregator(self.settings)

    def test_deduplication_merges_citations_and_pdf(self) -> None:
        # Crossref knows citation count and venue, arXiv knows free PDF and full abstract
        p_crossref = Paper(
            title="Attention Is All You Need",
            authors=["Ashish Vaswani"],
            year=2017,
            citations=115000,
            venue="NeurIPS",
            doi="10.5555/3295222.3295349",
            sources=["Crossref"],
            provider_rank=1,
        )
        p_arxiv = Paper(
            title="Attention is all you need!",
            authors=["Ashish Vaswani", "Noam Shazeer"],
            year=2017,
            citations=0,
            venue="arXiv (cs.CL)",
            abstract="The dominant sequence transduction models are based on attention.",
            arxiv_id="1706.03762",
            pdf_url="https://arxiv.org/pdf/1706.03762.pdf",
            sources=["arXiv"],
            provider_rank=0,
        )

        merged = self.agg.deduplicate_and_merge([[p_crossref], [p_arxiv]])
        self.assertEqual(len(merged), 1)
        m = merged[0]
        self.assertEqual(m.citations, 115000)
        self.assertEqual(m.pdf_url, "https://arxiv.org/pdf/1706.03762.pdf")
        self.assertEqual(m.venue, "NeurIPS")
        self.assertEqual(len(m.authors), 2)
        self.assertEqual(m.sources, ["Crossref", "arXiv"])
        self.assertIsNotNone(m.abstract)

    def test_hybrid_filters_strict_enforcement(self) -> None:
        now_year = dt.date.today().year
        pool = [
            Paper(
                title="Recent Open Paper",
                year=now_year - 1,
                citations=75,
                pdf_url="https://arxiv.org/pdf/2501.00001.pdf",
                is_review=False,
            ),
            Paper(
                title="Recent Closed Paper",
                year=now_year - 1,
                citations=200,
                pdf_url=None,
                is_review=False,
            ),
            Paper(
                title="Old Classic Survey: A Review",
                year=2018,
                citations=900,
                pdf_url="https://arxiv.org/pdf/1801.00001.pdf",
                is_review=True,
            ),
        ]

        f1 = SearchFilters(year_from=now_year - 2, min_citations=50, only_pdf=True)
        res1 = self.agg.apply_hybrid_filters(pool, f1)
        self.assertEqual([p.title for p in res1], ["Recent Open Paper"])

        f2 = SearchFilters(only_reviews=True, min_citations=100)
        res2 = self.agg.apply_hybrid_filters(pool, f2)
        self.assertEqual([p.title for p in res2], ["Old Classic Survey: A Review"])

    def test_curated_pack_assigns_roles(self) -> None:
        now_year = dt.date.today().year
        pool = [
            Paper(
                title="A Comprehensive Survey of Quantum Machine Learning",
                year=2022,
                citations=180,
                is_review=True,
                provider_rank=1,
            ),
            Paper(
                title="Quantum Algorithms for Linear Systems of Equations",
                year=2009,
                citations=4200,
                is_review=False,
                provider_rank=0,
            ),
            Paper(
                title="Scalable Quantum Machine Learning on Fault-Tolerant Hardware",
                year=now_year,
                citations=45,
                pdf_url="https://arxiv.org/pdf/2601.12345.pdf",
                is_review=False,
                provider_rank=2,
            ),
        ]
        filters = SearchFilters(sort_by=SortMode.CURATED)
        ranked = self.agg.rank_and_curate(pool, "quantum machine learning", filters)
        roles = [p.curated_role for p in ranked]
        self.assertIn("📚 Обзор", roles)
        self.assertIn("🏛 База / Классика", roles)
        self.assertIn("🚀 Свежий тренд", roles)

    def test_inline_modifiers_parsing(self) -> None:
        base = SearchFilters()
        q, flt = parse_inline_modifiers(
            "трансформеры для временных рядов year:2022-2025 cites:30 +pdf +review",
            base,
        )
        self.assertEqual(q, "трансформеры для временных рядов")
        self.assertEqual(flt.year_from, 2022)
        self.assertEqual(flt.year_to, 2025)
        self.assertEqual(flt.min_citations, 30)
        self.assertTrue(flt.only_pdf)
        self.assertTrue(flt.only_reviews)
        self.assertTrue(has_cyrillic(q))

        # Normal queries containing numbers like COVID-19 or GPT-4 must remain untouched
        q2, flt2 = parse_inline_modifiers("COVID-19 long term effects 2020", base)
        self.assertEqual(q2, "COVID-19 long term effects 2020")
        self.assertIsNone(flt2.year_from)

    def test_bibtex_and_state_store(self) -> None:
        p = Paper(
            title="Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks",
            authors=["Patrick Lewis", "Ethan Perez"],
            year=2020,
            venue="NeurIPS",
            doi="10.5555/rag2020",
        )
        bib = p.to_bibtex()
        self.assertIn("@article{lewis2020retrieval", bib)
        self.assertIn("Patrick Lewis and Ethan Perez", bib)

        store = BotStateStore(max_sessions=3)
        resp = SearchResponse(
            original_query="RAG",
            effective_query="RAG",
            was_translated=False,
            papers=[p],
            total_candidates=1,
            source_counts={"OpenAlex": 1},
            warnings=[],
            filters=SearchFilters(sources={SourceId.OPENALEX}),
        )
        s1 = store.save_session(101, resp)
        self.assertIsNotNone(store.get_session(s1.session_id))
        self.assertEqual(title_fingerprint("Hello, World!"), "helloworld")

    def test_ui_formatters_and_keyboards_limits(self) -> None:
        p = Paper(
            title="A Survey of <Transformers> & Attention in Biology",
            authors=["Alice Smith", "Bob Jones", "Carol White", "Dan Green"],
            year=2024,
            citations=120,
            venue="Nature Methods",
            abstract="Abstract text with <xml> & special symbols " * 80,
            doi="10.1038/s41592-024-00001-x",
            pdf_url="https://arxiv.org/pdf/2401.00001.pdf",
            is_review=True,
            sources=["OpenAlex", "arXiv"],
        )
        flt = SearchFilters(year_from=2022, min_citations=10, only_pdf=True)
        resp = SearchResponse(
            original_query="трансформеры в биологии",
            effective_query="transformers in biology",
            was_translated=True,
            papers=[p],
            total_candidates=5,
            source_counts={"OpenAlex": 3, "arXiv": 2},
            warnings=[],
            filters=flt,
        )

        page_html = format_search_page(resp, page=0, page_size=5)
        self.assertLessEqual(len(page_html), 4096)
        self.assertIn("&lt;Transformers&gt;", page_html)
        self.assertIn("Открытый PDF", page_html)

        detail_html = format_paper_detail(p, 1, 1)
        self.assertLessEqual(len(detail_html), 4096)

        panel_html = format_filters_panel(flt, active_query="трансформеры")
        self.assertIn("с 2022", panel_html)

        # Ensure every callback_data across all keyboards is strictly <= 64 bytes
        for kb in (
            build_search_results_keyboard("a1b2c3d4", resp, page=0),
            build_paper_detail_keyboard("a1b2c3d4", p, idx=0, back_page=0),
            build_filters_keyboard(flt, session_id="a1b2c3d4"),
        ):
            for row in kb.inline_keyboard:
                for btn in row:
                    if btn.callback_data:
                        self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)

    def test_parse_year_range_input(self) -> None:
        self.assertEqual(parse_year_range_input("2024"), (2024, 2024))
        self.assertEqual(parse_year_range_input("2021+"), (2021, None))
        self.assertEqual(parse_year_range_input("-2019"), (None, 2019))
        self.assertEqual(parse_year_range_input("2018-2023"), (2018, 2023))
        self.assertIsNone(parse_year_range_input("quantum computing"))

    def test_load_settings_webhook_and_port(self) -> None:
        import os
        from bot.config import load_settings

        old_env = {
            k: os.environ.get(k)
            for k in ("TELEGRAM_BOT_TOKEN", "PORT", "RENDER_EXTERNAL_URL", "WEBHOOK_BASE_URL")
        }
        try:
            os.environ["TELEGRAM_BOT_TOKEN"] = "123:test"
            os.environ["PORT"] = "7860"
            os.environ["RENDER_EXTERNAL_URL"] = "https://researchhub.onrender.com/"
            cfg = load_settings(require_token=True)
            self.assertEqual(cfg.port, 7860)
            self.assertEqual(cfg.webhook_base_url, "https://researchhub.onrender.com")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class TestWebhookStartup(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_startup_injects_bot_without_type_error(self) -> None:
        import logging
        from unittest.mock import AsyncMock, MagicMock
        from aiohttp import web
        from aiogram import Bot, Dispatcher
        import main as bot_main

        dp = Dispatcher()
        fake_bot = MagicMock(spec=Bot)
        fake_bot.set_my_commands = AsyncMock(return_value=True)
        fake_bot.set_webhook = AsyncMock(return_value=True)
        fake_bot.session = MagicMock()
        fake_bot.session.close = AsyncMock(return_value=None)

        settings = Settings(
            telegram_bot_token="123:test",
            webhook_base_url="https://example.onrender.com",
            webhook_secret="sec",
        )
        app = bot_main._build_webhook_app(
            bot=fake_bot,
            dp=dp,
            settings=settings,
            state_store=BotStateStore(),
            aggregator=ResearchAggregator(settings),
            http_session=MagicMock(),
            logger=logging.getLogger("test_webhook"),
        )

        runner = web.AppRunner(app)
        try:
            await runner.setup()
            fake_bot.set_my_commands.assert_awaited_once()
            fake_bot.set_webhook.assert_awaited_once()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
