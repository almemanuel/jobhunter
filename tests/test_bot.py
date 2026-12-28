"""Testes unitários para o Job Hunter Bot."""

from __future__ import annotations

import json
import sys
import tempfile
import types as pytypes
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

# Permite executar testes unitários mesmo em ambientes sem google-genai/requests instalados
if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ModuleNotFoundError:
        sys.modules["requests"] = MagicMock()

if "google.genai" not in sys.modules:
    try:
        from google import genai  # noqa: F401
    except ModuleNotFoundError:
        class _DummyObj:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

        google_mod = pytypes.ModuleType("google")
        genai_mod = pytypes.ModuleType("google.genai")
        genai_types_mod = pytypes.ModuleType("google.genai.types")
        genai_types_mod.GenerateContentConfig = _DummyObj
        genai_types_mod.Tool = _DummyObj
        genai_types_mod.GoogleSearch = _DummyObj
        genai_mod.types = genai_types_mod
        genai_mod.Client = MagicMock
        google_mod.genai = genai_mod
        sys.modules["google"] = google_mod
        sys.modules["google.genai"] = genai_mod
        sys.modules["google.genai.types"] = genai_types_mod

import auto_apply
import bot
import config
import cv_generator
import storage


class TestSeenJobsPersistence(unittest.TestCase):
    def test_load_and_save_respects_max_items_and_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen_jobs.json"
            ids = [f"job-{i}" for i in range(10)]
            bot.save_seen_jobs(ids, path=path, max_items=5)

            loaded_list, loaded_set = bot.load_seen_jobs(path=path)
            self.assertEqual(loaded_list, ["job-5", "job-6", "job-7", "job-8", "job-9"])
            self.assertEqual(loaded_set, set(loaded_list))

    def test_load_missing_file_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loaded_list, loaded_set = bot.load_seen_jobs(Path(tmp) / "missing.json")
            self.assertEqual(loaded_list, [])
            self.assertEqual(loaded_set, set())

    def test_load_dotenv_sets_missing_and_preserves_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                '# comentário\nJOBOT_TEST_A="valor_a"\nJOBOT_TEST_B=valor_b\n',
                encoding="utf-8",
            )
            with patch.dict("os.environ", {"JOBOT_TEST_B": "ja_definido"}, clear=False):
                config.load_dotenv(env_file)
                import os
                self.assertEqual(os.environ.get("JOBOT_TEST_A"), "valor_a")
                self.assertEqual(os.environ.get("JOBOT_TEST_B"), "ja_definido")
                os.environ.pop("JOBOT_TEST_A", None)


class TestWhitelistMatching(unittest.TestCase):
    def test_matches_br_remote_and_pg_case_and_accent_insensitive(self) -> None:
        self.assertTrue(bot.check_whitelist("Itau Unibanco")["in_br_remote"])
        self.assertTrue(bot.check_whitelist("AGUIA SISTEMAS S.A.")["in_pg"])
        self.assertTrue(bot.check_whitelist("nstech")["in_br_remote"])
        self.assertTrue(bot.check_whitelist("nstech")["in_pg"])

    def test_short_names_do_not_false_positive(self) -> None:
        self.assertFalse(bot.check_whitelist("1999 Tech Solutions")["in_whitelist"])
        self.assertFalse(bot.check_whitelist("Nohon Labs")["in_whitelist"])
        self.assertTrue(bot.check_whitelist("99 Tecnologia")["in_br_remote"])


class TestNormalizationAndDates(unittest.TestCase):
    def test_is_within_last_24h(self) -> None:
        recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
        self.assertTrue(bot._is_within_last_24h(recent))
        self.assertFalse(bot._is_within_last_24h(old))
        self.assertFalse(bot._is_within_last_24h(None))

    def test_deduplicate_batch(self) -> None:
        jobs = [
            {"job_id": "1", "job_title": "AI Engineer", "employer_name": "Nubank"},
            {"job_id": "1", "job_title": "AI Engineer", "employer_name": "Nubank"},
            {"job_id": "2", "job_title": "AI Engineer", "employer_name": "nubank"},
            {"job_id": "3", "job_title": "Data Engineer", "employer_name": "iFood"},
        ]
        unique = bot.deduplicate_batch(jobs)
        self.assertEqual([j["job_id"] for j in unique], ["1", "3"])

    def test_select_best_apply_link_prefers_company_and_blacklists_talent(self) -> None:
        raw = {
            "job_id": "j1",
            "job_title": "Analytics Engineer",
            "employer_name": "Omie",
            "job_apply_link": "https://br.talent.com/view?id=646793688390964837",
            "apply_options": [
                {"apply_link": "https://br.talent.com/view?id=646793688390964837", "is_direct": False},
                {"apply_link": "https://www.linkedin.com/jobs/view/123", "is_direct": False},
                {"apply_link": "https://omie.gupy.io/jobs/999", "is_direct": True},
            ],
        }
        primary, fallback = bot.select_best_apply_link(raw)
        self.assertEqual(primary, "https://omie.gupy.io/jobs/999")
        self.assertEqual(fallback, "")

    def test_select_best_apply_link_uses_company_search_when_only_blacklisted(self) -> None:
        raw = {
            "job_id": "j2",
            "job_title": "AI Engineer",
            "employer_name": "Indicium",
            "job_apply_link": "https://br.talent.com/view?id=646793688390964837",
            "apply_options": [
                {"apply_link": "https://br.talent.com/view?id=646793688390964837", "is_direct": False},
            ],
        }
        primary, fallback = bot.select_best_apply_link(raw)
        self.assertIn("linkedin.com/jobs/search/", primary)
        self.assertIn("Indicium", primary)
        self.assertEqual(fallback, "https://br.talent.com/view?id=646793688390964837")

    def test_select_best_apply_link_demotes_unofficial_aggregator_to_fallback(self) -> None:
        raw = {
            "job_id": "j3",
            "job_title": "Data Engineer",
            "employer_name": "Empresa Desconhecida XYZ",
            "job_apply_link": "https://www.simplyhired.com.br/job/xyz",
            "apply_options": [
                {"apply_link": "https://www.simplyhired.com.br/job/xyz", "is_direct": False},
            ],
        }
        primary, fallback = bot.select_best_apply_link(raw)
        self.assertIn("linkedin.com/jobs/search/", primary)
        self.assertEqual(fallback, "https://www.simplyhired.com.br/job/xyz")

    def test_ats_job_matches_filters(self) -> None:
        self.assertTrue(bot._ats_job_matches_filters("Senior Analytics Engineer", "Brazil - Remote"))
        self.assertTrue(bot._ats_job_matches_filters("AI Engineer", "Remote - LATAM"))
        self.assertFalse(bot._ats_job_matches_filters("Senior Analytics Engineer", "San Francisco, CA"))
        self.assertFalse(bot._ats_job_matches_filters("AI Engineer", "United Kingdom"))
        self.assertFalse(bot._ats_job_matches_filters("AI Engineer", "Remote - United States"))
        self.assertFalse(bot._ats_job_matches_filters("Account Executive", "Brazil - Remote"))

    def test_matches_employer_domain_ignores_stopwords_and_blacklisted_domains(self) -> None:
        self.assertFalse(bot._matches_employer_domain("https://bancodeempregos.com.br/vaga/1", "Banco Alfa"))
        self.assertFalse(bot._matches_employer_domain("https://techvagas.com/vaga/1", "Tech Solutions"))
        self.assertFalse(bot._matches_employer_domain("https://br.indeed.com/viewjob?jk=1", "Indeed"))
        self.assertTrue(bot._matches_employer_domain("https://carreiras.bancobv.com.br/vaga/1", "BancoBV"))
        self.assertTrue(bot._matches_employer_domain("https://jobs.dbccompany.com.br/vagas/1", "DBC Company"))


class TestJsonExtractionAndTelegram(unittest.TestCase):
    def test_extract_json_from_fenced_markdown(self) -> None:
        text = 'Pesquisa concluída.\n```json\n{"match": true, "score": 8}\n```'
        parsed = bot.extract_json_from_text(text)
        self.assertEqual(parsed, {"match": True, "score": 8})

    def test_normalize_evaluation_caps_score_when_rejected(self) -> None:
        normalized = bot._normalize_evaluation({"match": False, "score": 10}, na_whitelist=False)
        self.assertFalse(normalized["match"])
        self.assertEqual(normalized["score"], 6)

    def test_format_telegram_message_escapes_markdown(self) -> None:
        job = {
            "job_title": "AI_Engineer *Senior*",
            "employer_name": "Nubank [BR]",
            "job_apply_link": "https://example.com/job(1)",
        }
        evaluation = {
            "categoria": "BR Remoto CLT",
            "regime_detectado": "CLT",
            "score": 9,
            "clima_e_cultura": "Flexível_e_remoto",
            "motivo": "Aderente ao perfil",
            "destaque_cv": "RAG e LangChain",
        }
        msg = bot.format_telegram_message(job, evaluation)
        self.assertIn(r"🎯 *AI\_Engineer \*Senior\** — Nubank \[BR]", msg)
        self.assertIn("📌 BR Remoto CLT · CLT · *9/10*", msg)
        self.assertIn("https://example.com/job(1%29", msg)


class TestEvaluationRouting(unittest.TestCase):
    def test_stage_a_uses_json_schema(self) -> None:
        client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = json.dumps(
            {
                "match": True,
                "score": 9,
                "na_whitelist": True,
                "categoria": "BR Remoto CLT",
                "regime_detectado": "CLT",
                "clima_e_cultura": "Empresa na whitelist com cultura remota.",
                "motivo": "Excelente fit técnico e cultural.",
                "destaque_cv": "Destacar agentes de IA no iFood.",
            }
        )
        client.models.generate_content.return_value = mock_resp

        job = {
            "job_id": "abc",
            "job_title": "AI Engineer",
            "employer_name": "Nubank",
            "job_city": "",
            "job_state": "",
            "job_country": "BR",
            "job_is_remote": True,
            "job_description": "CLT 100% remoto com LangChain e Python.",
            "job_apply_link": "https://nubank.com.br/jobs/1",
        }
        wl = bot.check_whitelist(job["employer_name"])
        result = bot.evaluate_job(client, job, wl)
        self.assertTrue(result["match"])
        self.assertEqual(result["score"], 9)
        call_kwargs = client.models.generate_content.call_args.kwargs
        self.assertEqual(call_kwargs["model"], config.GEMINI_MODEL)
        self.assertEqual(call_kwargs["config"].response_mime_type, "application/json")

    def test_stage_b_uses_google_search_and_fallback_conversion(self) -> None:
        client = MagicMock()
        search_resp = MagicMock()
        search_resp.text = "Não encontrei evidências concretas sobre a empresa UnknownTech."
        structured_resp = MagicMock()
        structured_resp.text = json.dumps(
            {
                "match": False,
                "score": 2,
                "na_whitelist": False,
                "categoria": "Descartada",
                "regime_detectado": "Não especificado",
                "clima_e_cultura": "Sem evidências públicas suficientes.",
                "motivo": "Descartada pela trava de reputação.",
                "destaque_cv": "N/A",
            }
        )
        client.models.generate_content.side_effect = [search_resp, structured_resp]

        job = {
            "job_id": "xyz",
            "job_title": "AI Engineer",
            "employer_name": "UnknownTech",
            "job_city": "",
            "job_state": "",
            "job_country": "US",
            "job_is_remote": True,
            "job_description": "Remote AI role.",
            "job_apply_link": "https://unknowntech.example/jobs/1",
        }
        wl = bot.check_whitelist(job["employer_name"])
        result = bot.evaluate_job(client, job, wl)
        self.assertFalse(result["match"])
        self.assertEqual(client.models.generate_content.call_count, 2)
        first_config = client.models.generate_content.call_args_list[0].kwargs["config"]
        self.assertTrue(first_config.tools)

    @patch("bot.time.sleep", return_value=None)
    def test_backoff_retries_on_429(self, mock_sleep: MagicMock) -> None:
        calls = {"n": 0}

        def flaky() -> str:
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return "ok"

        self.assertEqual(bot._call_with_backoff(flaky), "ok")
        self.assertEqual(calls["n"], 2)
        self.assertEqual(mock_sleep.call_count, 1)

    def test_daily_quota_error_does_not_retry(self) -> None:
        calls = {"n": 0}

        def exhausted() -> str:
            calls["n"] += 1
            raise RuntimeError("429 GenerateRequestsPerDayPerProjectPerModel-FreeTier")

        with self.assertRaises(bot.DailyQuotaExceededError):
            bot._call_with_backoff(exhausted)
        self.assertEqual(calls["n"], 1)

    def test_evaluate_job_with_fallback_switches_on_quota_or_404(self) -> None:
        client = MagicMock()
        ok_resp = MagicMock()
        ok_resp.text = json.dumps(
            {
                "match": True,
                "score": 8,
                "na_whitelist": True,
                "categoria": "BR Remoto CLT",
                "regime_detectado": "CLT",
                "clima_e_cultura": "Whitelist.",
                "motivo": "Bom fit.",
                "destaque_cv": "Python + LLMs",
            }
        )
        client.models.generate_content.side_effect = [
            RuntimeError("404 NOT_FOUND model discontinued"),
            RuntimeError("429 GenerateRequestsPerDayPerProjectPerModel-FreeTier"),
            ok_resp,
        ]
        job = {
            "job_id": "fb1",
            "job_title": "AI Engineer",
            "employer_name": "Nubank",
            "job_city": "",
            "job_state": "",
            "job_country": "BR",
            "job_is_remote": True,
            "job_description": "CLT remoto.",
            "job_apply_link": "https://nubank.com.br/jobs/fb1",
        }
        exhausted: set[str] = set()
        result, used_model = bot.evaluate_job_with_fallback(
            client,
            job,
            bot.check_whitelist("Nubank"),
            ["model-404", "model-quota", "model-ok"],
            exhausted,
        )
        self.assertTrue(result["match"])
        self.assertEqual(used_model, "model-ok")
        self.assertEqual(exhausted, {"model-404", "model-quota"})


class TestMasterProfileAndCvGenerator(unittest.TestCase):
    def test_profile_md_loads_experiences_startup_and_roadmap(self) -> None:
        profile = config.load_candidate_profile("profile.md")
        self.assertIn("Valence Tech", profile)
        self.assertIn("Calvarium", profile)
        self.assertIn("PM/PO", profile)
        self.assertIn("Roadmap de Aprofundamento", profile)
        self.assertIn("dbt Core", profile)
        self.assertIn("FiqOn", profile)

    def test_render_cv_pdf_generates_valid_pdf_bytes(self) -> None:
        sample = {
            "headline": "AI Engineer | Data Platform & LLM Systems",
            "resumo": "Engenheiro focado em plataformas de dados e agentes de IA.",
            "competencias": ["Python", "SQL", "Databricks", "LangChain", "Prefect"],
            "experiencias": [
                {
                    "cargo": "Analista de Dados Pleno",
                    "empresa": "Faculdade UNIGUAÇU (Uniscale)",
                    "periodo": "09/2026 - Presente",
                    "bullets": ["Desenvolvimento de produtos de dados ponta a ponta com FastAPI e React."],
                }
            ],
            "formacao": ["Bacharelado em Ciência da Computação — UTFPR (2021 - 2026)"],
            "destaque_extra": "Iniciação Científica em anonimização de PII com OpenCV, OCR e LLMs.",
        }
        pdf_bytes = cv_generator.render_cv_pdf(sample)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 500)
        self.assertEqual(
            cv_generator.build_cv_filename({"employer_name": "Spotify", "job_title": "AI Engineer"}),
            "CV_Emanuel_Almeida_Spotify_AI_Engineer.pdf",
        )


class TestFourLayerDeduplication(unittest.TestCase):
    def test_canonical_company_and_title_normalize_aliases_and_codes(self) -> None:
        self.assertEqual(storage.canonical_company("CI&T"), storage.canonical_company("Ciandt"))
        self.assertEqual(storage.canonical_company("Stone Co."), storage.canonical_company("Stone"))
        self.assertEqual(
            storage.canonical_title("[Job - 32496] AI Engineer/Software Architect, Brazil"),
            storage.canonical_title("AI Engineer Software Architect"),
        )

    def test_storage_4_layers_block_reposted_variants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = storage.JobStorage(database_url="", json_path=Path(tmp) / "seen.json")
            store.connect()
            long_desc = "Construcao de pipelines de dados escalaveis com Python, Databricks, dbt Core, SQL avancado e agentes de IA em ambiente 100% remoto CLT com autonomia tecnica."
            job1 = {
                "job_id": "id-1",
                "employer_name": "CI&T",
                "job_title": "[Job - 32496] AI Engineer Mid-level, Brazil",
                "job_apply_link": "https://jobs.lever.co/ciandt/abc?utm_source=linkedin",
                "job_description": long_desc,
            }
            store.record_job(job1, {"match": True, "score": 9}, model_used="gemini-3.5-flash-lite", notified=True)

            # Layer 1: mesmo job_id
            self.assertEqual(store.is_duplicate({"job_id": "id-1"}), (True, "job_id"))
            # Layer 2: mesma URL sem utm
            self.assertEqual(
                store.is_duplicate({"job_id": "id-2", "job_apply_link": "https://jobs.lever.co/ciandt/abc"}),
                (True, "url"),
            )
            # Layer 3: mesmo hash de descrição mesmo com empresa/título diferentes
            self.assertEqual(
                store.is_duplicate({"job_id": "id-3", "employer_name": "Outra", "job_title": "Outro", "job_description": long_desc}),
                (True, "description_hash"),
            )
            # Layer 4: alias de empresa (Ciandt == CI&T) + título similar sem código
            self.assertEqual(
                store.is_duplicate({"job_id": "id-4", "employer_name": "Ciandt", "job_title": "AI Engineer Mid-level"}),
                (True, "company_title"),
            )
            store.close()


class TestAutoApplyAndCandidateAnswers(unittest.TestCase):
    def test_detect_portal_classifies_ats_and_login_sites(self) -> None:
        self.assertEqual(auto_apply.detect_portal("https://job-boards.greenhouse.io/gympass/jobs/123"), "greenhouse")
        self.assertEqual(auto_apply.detect_portal("https://jobs.lever.co/ciandt/abc"), "lever")
        self.assertEqual(auto_apply.detect_portal("https://jobs.ashbyhq.com/snowflake/xyz"), "ashby")
        self.assertEqual(auto_apply.detect_portal("https://omie.gupy.io/jobs/999"), "requires_login")
        self.assertEqual(auto_apply.detect_portal("https://www.linkedin.com/jobs/view/123"), "requires_login")

    def test_match_answer_for_field_uses_defaults_and_custom_keys(self) -> None:
        answers = {k: v[1] for k, v in config.DEFAULT_CANDIDATE_ANSWERS.items()}
        answers["pretensao_beneficios"] = "VR + Plano de saúde"
        self.assertEqual(auto_apply.match_answer_for_field("GitHub Profile *", answers), "https://github.com/almemanuel")
        self.assertEqual(auto_apply.match_answer_for_field("Notice Period / Aviso prévio", answers), "30 dias")
        self.assertEqual(auto_apply.match_answer_for_field("Pretensão salarial (R$)", answers), "5500")
        self.assertEqual(auto_apply.match_answer_for_field("Salary expectation (USD)", answers), "2500")
        self.assertEqual(auto_apply.match_answer_for_field("Pretensão benefícios", answers), "VR + Plano de saúde")

    def test_try_auto_apply_exits_cleanly_on_login_portal(self) -> None:
        res = auto_apply.try_auto_apply(
            job={"job_apply_link": "https://omie.gupy.io/jobs/1"},
            pdf_bytes=None,
            pdf_name="",
            candidate_answers={},
            dry_run=True,
        )
        self.assertEqual(res.status, "requires_login")
        self.assertIn("gupy.io", res.reason)

    def test_blacklisted_employers_and_new_whitelist_companies(self) -> None:
        self.assertTrue(bot.is_blacklisted_employer("Jobgether"))
        self.assertTrue(bot.is_blacklisted_employer("BairesDev"))
        self.assertTrue(bot.is_blacklisted_employer("Netvagas"))
        self.assertFalse(bot.is_blacklisted_employer("Blip"))
        self.assertTrue(bot.check_whitelist("Blip")["in_br_remote"])
        self.assertTrue(bot.check_whitelist("TotalPass")["in_br_remote"])
        self.assertTrue(bot.check_whitelist("Stone Co.")["in_br_remote"])

    def test_linkedin_url_cleaning_and_search_label(self) -> None:
        cleaned = bot._clean_linkedin_view_url(
            "https://www.linkedin.com/jobs/view/123456789/?trk=public_jobs&refId=abc"
        )
        self.assertEqual(cleaned, "https://www.linkedin.com/jobs/view/123456789")

        search_url = bot._build_linkedin_search_url("Nubank", "[Job - 999] AI Engineer (Remote)")
        self.assertIn("linkedin.com/jobs/search/", search_url)
        self.assertNotIn("999", search_url)

        msg = bot.format_telegram_message(
            {
                "job_title": "AI Engineer",
                "employer_name": "Nubank",
                "job_apply_link": search_url,
                "job_fallback_link": "https://example.com/fallback",
            },
            {
                "categoria": "BR Remoto CLT",
                "regime_detectado": "CLT",
                "score": 8,
                "clima_e_cultura": "Bom clima.",
                "motivo": "Fit técnico.",
            },
        )
        self.assertIn("Buscar vaga no LinkedIn", msg)

    def test_is_url_reachable_checks_linkedin_view_status(self) -> None:
        resp_404 = MagicMock(status_code=404)
        resp_200 = MagicMock(status_code=200)
        with patch("bot.requests.get", return_value=resp_404):
            self.assertFalse(bot._is_url_reachable("https://www.linkedin.com/jobs/view/999999"))
        with patch("bot.requests.get", return_value=resp_200):
            self.assertTrue(bot._is_url_reachable("https://www.linkedin.com/jobs/view/123456"))

    def test_collect_ats_slugs_includes_mapped_board_slug(self) -> None:
        slugs = bot._collect_ats_slugs_for_company("Wellhub")
        self.assertIn("gympass", slugs)

    def test_auto_apply_option_matching_and_eeo(self) -> None:
        answers = {k: v[1] for k, v in config.DEFAULT_CANDIDATE_ANSWERS.items()}
        self.assertEqual(
            auto_apply.match_answer_for_field("Are you legally authorized to work in Brazil?", answers),
            "Sim",
        )
        self.assertEqual(
            auto_apply.match_answer_for_field("Gender identity", answers),
            "__DECLINE_EEO__",
        )
        opts = [
            {"value": "", "text": "Select..."},
            {"value": "y", "text": "Yes"},
            {"value": "n", "text": "No"},
        ]
        self.assertEqual(auto_apply._match_option_index(opts, "Sim"), 1)
        eeo_opts = [
            {"value": "m", "text": "Male"},
            {"value": "d", "text": "I don't wish to answer"},
        ]
        self.assertEqual(auto_apply._match_option_index(eeo_opts, "__DECLINE_EEO__"), 1)


if __name__ == "__main__":
    unittest.main()
