"""실제 공개 자료·예외 입력·Solar 응답 검증과 화면 동작을 확인합니다.

실행: uv run python -m unittest discover -s tests -v
실제 Solar 호출과 비밀 설정 파일 읽기는 수행하지 않습니다.
"""

import os
import unittest
from datetime import date
from unittest.mock import patch

import httpx
from openai import APIConnectionError
from streamlit.testing.v1 import AppTest

import app


class MarketAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.key_patch = patch.dict(os.environ, {"UPSTAGE_API_KEY": ""})
        self.key_patch.start()
        self.chat_patch = patch("app.chat")
        self.chat = self.chat_patch.start()

    def tearDown(self):
        self.chat_patch.stop()
        self.key_patch.stop()

    def analyze(self, question=app.QUESTION_EXAMPLE):
        return app.feature_1(question)

    def test_normal_question_uses_verified_public_figures(self):
        report = self.analyze()
        self.assertEqual(report["kind"], "analysis")
        self.assertEqual(report["target"]["name"], "청파동")
        self.assertEqual(report["target"]["industry"], "커피-음료")
        self.assertEqual(report["target"]["sales"], 2833570000)
        self.assertEqual(report["target"]["stores"], 97)
        self.assertEqual(report["target"]["population"], 7206085)
        self.assertTrue(any("세부 운영 형태" in message for message in report["limitations"]))
        self.chat.assert_not_called()

    def test_comparison_uses_same_period_and_industry(self):
        report = self.analyze()
        self.assertEqual(report["other"]["name"], "남영동")
        self.assertEqual(report["target"]["industry"], report["other"]["industry"])
        self.assertEqual(report["target"]["period"], report["other"]["period"])
        self.assertNotEqual(report["target"]["code"], report["other"]["code"])
        sales = report["comparisons"][0]
        self.assertEqual(sales["difference"], -1577478423)
        self.assertAlmostEqual(sales["percentage"], -35.7619838126)

    def test_explicit_comparison_region(self):
        report = self.analyze("서울 용산구 청파동과 한남동의 카페 상권을 비교해 주세요.")
        self.assertEqual(report["other"]["name"], "한남동")

    def test_simple_region_and_industry_are_accepted(self):
        self.assertEqual(self.analyze("용산구 청파동 카페")["kind"], "analysis")

    def test_sources_period_and_units_are_available(self):
        report = self.analyze()
        self.assertEqual(report["metadata"]["period"], "20254")
        self.assertEqual(set(report["metadata"]["sources"]), {"sales", "stores", "population"})
        self.assertEqual([r["unit"] for r in report["comparisons"]], ["원", "개", "명"])
        self.assertTrue(all(s["url"].startswith("https://data.seoul.go.kr/") for s in report["metadata"]["sources"].values()))

    def test_empty_and_whitespace_do_not_read_data_or_call_solar(self):
        with patch("app.load_market_data") as data:
            for text in ("", "   ", "\n\t"):
                self.assertFalse(app.is_recipe_request(text))
                self.assertIn("비어", self.analyze(text)["message"])
            data.assert_not_called()
        self.chat.assert_not_called()

    def test_unrelated_question_is_redirected(self):
        report = self.analyze("초콜릿 케이크 만드는 방법을 알려 주세요.")
        self.assertEqual(report["kind"], "notice")
        self.assertIn("서울 상권", report["message"])
        self.assertIn("예:", report["message"])
        self.chat.assert_not_called()

    def test_unavailable_region_industry_or_period_is_not_fabricated(self):
        for question in (
            "서울 없는동에서 카페 창업을 검토해 주세요.",
            "청파동 우주선 제조업 창업을 검토해 주세요.",
            "2026년 4분기 청파동 카페 상권을 비교해 주세요.",
            "2025년 2분기 청파동 카페 상권을 비교해 주세요.",
            "용산구 청파동과 없는동의 카페 상권을 비교해 주세요.",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.analyze(question)["kind"], "notice")
        self.chat.assert_not_called()

    def test_non_seoul_region_with_same_dong_name_is_rejected(self):
        self.assertIn("서울 밖", self.analyze("부산 사직동 카페 창업을 검토해 주세요.")["message"])

    def test_non_seoul_notice_precedes_recipe_notice(self):
        with patch("app.load_market_data") as data:
            for question in ("부산 사직동 카페의 커피 레시피를 알려 주세요.", "인천에서 케이크 만드는 방법을 알려 주세요."):
                with self.subTest(question=question):
                    self.assertTrue(self.analyze(question)["message"].startswith("서울 밖"))
            data.assert_not_called()
        self.chat.assert_not_called()

    def test_recipe_detection_allows_business_plan_requests(self):
        report = self.analyze("용산구 청파동 카페 창업 계획서 만드는 방법과 상권 분석을 알려 주세요.")
        self.assertEqual(report["kind"], "analysis")
        with patch("app.load_market_data") as data:
            for question in ("청파동 카페에서 커피를 만드는 방법을 알려 주세요.", "청파동 카페의 레시피를 알려 주세요.", "케이크 조리법을 알려 주세요."):
                self.assertEqual(self.analyze(question)["message"], app.TOPIC_HELP)
            data.assert_not_called()
        self.chat.assert_not_called()

    def test_beverage_sales_questions_are_not_recipe_requests(self):
        for question in (
            "청파동에서 커피 매출이 어떤지 알려 주세요.",
            "청파동 카페의 음료 매출을 비교해 주세요.",
            "청파동에서 라떼를 파는 카페의 상권을 알려 주세요.",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.analyze(question)["kind"], "analysis")
        for beverage in ("커피", "음료", "라떼"):
            self.assertFalse(app.is_recipe_request(f"청파동의 {beverage} 매출을 알려 주세요."))

    def test_manufacturing_requests_do_not_depend_on_product_names(self):
        with patch("app.load_market_data") as data:
            for question in (
                "청파동 카페에서 딸기 스무디 만드는 법을 알려 주세요.",
                "청파동 카페에서 말차를 만드는 방법을 알려 주세요.",
                "라떼 제조 방법을 알려 주세요.",
                "음료 조리법을 알려 주세요.",
                "카페 사업 계획서 만드는 방법과 커피 제조법을 알려 주세요.",
            ):
                with self.subTest(question=question):
                    self.assertEqual(self.analyze(question)["message"], app.TOPIC_HELP)
            data.assert_not_called()
        self.chat.assert_not_called()

    def test_business_plan_creation_remains_an_app_question(self):
        for question in (
            "청파동 카페 사업 계획서를 만드는 방법과 매출을 알려 주세요.",
            "청파동 카페 창업계획서 만드는 법과 상권 분석을 알려 주세요.",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.analyze(question)["kind"], "analysis")

    def test_metropolitan_names_particles_and_compact_addresses_are_outside_seoul(self):
        with patch("app.load_market_data") as data:
            for question in (
                "부산", "인천", "대구", "광주", "대전", "울산", "세종",
                "부산광역시", "세종특별자치시", "인천광역시의 카페 매출을 알려 주세요.",
                "부산 해운대구의 카페 매출을 알려 주세요.",
                "부산은 카페 창업에 어떤가요?", "인천도 카페 창업에 어떤가요?",
                "부산해운대구 카페 매출을 알려 주세요.", "부산해운대구의 카페 매출을 알려 주세요.",
            ):
                with self.subTest(question=question):
                    self.assertTrue(self.analyze(question)["message"].startswith("서울 밖"))
            data.assert_not_called()
        self.chat.assert_not_called()

    def test_seoul_names_and_sejong_ro_are_not_outside_regions(self):
        for question in (
            "서울 용산구 청파동 카페 매출을 알려 주세요.",
            "서울시 용산구 청파동 카페 매출을 알려 주세요.",
            "서울특별시 용산구 청파동 카페 매출을 알려 주세요.",
            "서울 종로구 사직동에서 세종로 근처 카페의 매출을 알려 주세요.",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.analyze(question)["kind"], "analysis")

    def test_industry_notice_precedes_period_and_region_checks(self):
        for question in (
            "2026년 2분기 없는동의 매출을 비교해 주세요.",
            "2026년 2분기 청파동의 카페와 제과점 매출을 비교해 주세요.",
            "카페와 제과점 창업을 비교해 주세요.",
            "청파동의 우주선 제조업 매출을 알려 주세요.",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.analyze(question)["message"], app.INDUSTRY_HELP)
        self.chat.assert_not_called()

    def test_aliases_of_one_industry_are_not_treated_as_multiple_industries(self):
        report = self.analyze("청파동의 카페, 커피-음료 업종 매출을 비교해 주세요.")
        self.assertEqual(report["kind"], "analysis")
        self.assertEqual(report["target"]["industry"], "커피-음료")

    def test_background_dates_do_not_replace_requested_period(self):
        for question in (
            "2024년 2분기 기사를 읽었어요. 2025년 4분기 청파동 카페 매출을 분석해 주세요.",
            "2025년 4분기 청파동 카페 매출을 분석해 주세요. 2024년 2분기는 참고만 해 주세요.",
            "2024년에 카페를 창업했어요. 청파동 카페 상권을 분석해 주세요.",
            "예시: 2024년 2분기. 2025년 4분기 청파동 카페 매출을 분석해 주세요.",
            "작년 같은 분기 기사를 봤어요. 2025년 4분기 청파동 카페 매출을 분석해 주세요.",
            "2024년 기사를 읽었어요. 4분기 청파동 카페 매출을 분석해 주세요.",
        ):
            with self.subTest(question=question):
                report = self.analyze(question)
                self.assertEqual(report["kind"], "analysis")
                self.assertEqual(report["target"]["period"], "20254")
                self.assertTrue(any("배경으로 언급한 시점" in text for text in report["limitations"]))
        self.chat.assert_not_called()

    def test_unavailable_requested_dates_are_still_rejected(self):
        for question, expected in (
            ("2024년 2분기 기사를 읽었어요. 2026년 4분기 청파동 카페 매출을 분석해 주세요.", "2026년 4분기"),
            ("2025년 4분기와 2024년 4분기 청파동 카페 매출을 비교해 주세요.", "2024년 4분기"),
            ("2025년 2분기와 4분기 청파동 카페 매출을 비교해 주세요.", "2025년 2분기"),
            ("2026년 4분기 청파동 카페 매출을 분석하고 이전 자료는 참고만 해 주세요.", "2026년 4분기"),
        ):
            with self.subTest(question=question):
                report = self.analyze(question)
                self.assertEqual(report["kind"], "notice")
                self.assertIn("요청한 시점의 자료가 없습니다", report["message"])
                self.assertIn(expected, report["message"])
        self.chat.assert_not_called()

    def test_relative_periods_use_korean_current_date_or_explicit_reference(self):
        for question, expected, ignored in (
            ("작년 같은 분기 청파동 카페 매출을 분석해 주세요.", [(2025, 4)], False),
            ("올해 4분기 청파동 카페 매출을 분석해 주세요.", [(2026, 4)], False),
            ("2025년 4분기와 전년 같은 분기 매출을 비교해 주세요.", [(2025, 4), (2024, 4)], False),
            ("작년에 창업했어요. 2025년 4분기 매출을 분석해 주세요.", [(2025, 4)], True),
        ):
            with self.subTest(question=question):
                periods, background, _ = app.find_requested_periods(question, today=date(2026, 12, 7))
                self.assertEqual((periods, background), (expected, ignored))

    def test_relative_year_basis_in_results_and_notices(self):
        with patch("app.datetime") as clock:
            clock.now.return_value.date.return_value = date(2026, 12, 7)
            for word in ("작년", "전년", "지난해"):
                with self.subTest(word=word):
                    report = self.analyze(f"{word} 청파동 카페 매출")
                    self.assertIn(f"‘{word}’의 기준은 질문일의 서울 기준 연도(2026년)이며, 조회 시점은 2025년입니다.", report["limitations"])
            message = self.analyze("내년 청파동 카페 매출")["message"]
            self.assertIn("질문일의 서울 기준 연도(2026년)", message)
            self.assertIn("조회 시점은 2027년", message)
            message = self.analyze("2025년 4분기와 전년 같은 분기 청파동 카페 매출")["message"]
            self.assertIn("앞서 요청한 2025년", message)
            self.assertIn("조회 시점은 2024년 4분기", message)
            report = self.analyze("작년에 창업했어요. 청파동 카페 매출을 알려 주세요.")
            self.assertFalse(any("질문일" in note for note in report["limitations"]))

    def test_ambiguous_dong_requires_district(self):
        self.assertEqual(self.analyze("신사동 카페 상권을 분석해 주세요.")["kind"], "notice")
        report = self.analyze("서울 강남구 신사동 카페 상권을 분석해 주세요.")
        self.assertEqual(report["target"]["district"], "강남구")

    def test_missing_values_stay_missing_and_zero_is_not_divided(self):
        left = {"sales": None, "stores": 1, "population": 0}
        right = {"sales": 50, "stores": 0, "population": None}
        items = app.compare_values(left, right)
        self.assertIsNone(items[0]["difference"])
        self.assertEqual(items[1]["difference"], 1)
        self.assertIsNone(items[1]["percentage"])
        self.assertIsNone(items[2]["difference"])
        self.assertEqual(app.format_value(None, "원"), "자료 없음")

    def test_missing_metrics_and_comparison_have_explicit_limits(self):
        metadata, rows = app.load_market_data()
        only = [dict(next(r for r in rows if r["code"] == "11170555" and r["industry"] == "커피-음료"))]
        only[0]["sales"] = None
        with patch("app.load_market_data", return_value=(metadata, only)):
            report = self.analyze()
        self.assertIsNone(report["target"]["sales"])
        self.assertIsNone(report["other"])
        self.assertEqual(report["comparisons"], [])
        self.assertTrue(any("비교 상권 자료가 없어" in text for text in report["limitations"]))

    def test_solar_only_selects_existing_verified_sentences(self):
        baseline = self.analyze()
        codes = ["population_limit", "review", "population", "stores", "sales"]
        self.chat.return_value = app.ReviewOrder(priority=codes)
        with patch.dict(os.environ, {"UPSTAGE_API_KEY": "테스트용"}):
            report = self.analyze()
        self.assertEqual(report["insights"], baseline["insights"][::-1])
        self.chat.assert_called_once()
        self.assertEqual(self.chat.call_args.kwargs["model"], app.MODEL)
        self.assertIs(self.chat.call_args.kwargs["schema"], app.ReviewOrder)

    def test_invalid_or_injected_solar_output_keeps_verified_results(self):
        baseline = self.analyze()
        for codes in (["review"], ["sales", "stores", "population", "review", "review"]):
            self.chat.return_value = app.ReviewOrder(priority=codes)
            with patch.dict(os.environ, {"UPSTAGE_API_KEY": "테스트용"}):
                report = self.analyze()
            self.assertEqual(report["insights"], baseline["insights"])
            self.assertIn("기본 검토 순서", report["solar_status"])

        with self.assertRaises(ValueError):
            app.ReviewOrder(priority=["가짜 수치"])
        self.chat.side_effect = ValueError("응답 형식 오류")
        with patch.dict(os.environ, {"UPSTAGE_API_KEY": "테스트용"}):
            report = self.analyze()
        self.assertEqual(report["insights"], baseline["insights"])

    def test_solar_connection_failure_keeps_data_and_calculations(self):
        self.chat.side_effect = APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
        with patch.dict(os.environ, {"UPSTAGE_API_KEY": "테스트용"}):
            report = self.analyze()
        self.assertEqual(report["target"]["sales"], 2833570000)
        self.assertEqual(len(report["comparisons"]), 3)
        self.assertIn("계속 제공합니다", report["solar_status"])


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.key_patch = patch.dict(os.environ, {"UPSTAGE_API_KEY": ""})
        self.dotenv_patch = patch("dotenv.load_dotenv")
        self.chat_patch = patch("solar.chat")
        self.key_patch.start()
        self.dotenv_patch.start()
        self.chat = self.chat_patch.start()

    def tearDown(self):
        self.chat_patch.stop()
        self.dotenv_patch.stop()
        self.key_patch.stop()

    def test_launch_normal_empty_and_unrelated_inputs(self):
        screen = AppTest.from_file(str(app.Path(app.__file__)), default_timeout=30).run()
        self.assertEqual(len(screen.exception), 0)
        self.assertEqual(screen.title[0].value, "서울 창업 상권 비교")
        self.assertEqual([field.label for field in screen.text_area], ["창업을 검토할 서울 행정동과 업종", "지도에서 살펴볼 서울 행정동"])
        self.assertEqual([button.label for button in screen.button], ["다른 동네와 상권 비교하기", "상권 위치 보기"])

        screen.text_area[0].set_value(app.QUESTION_EXAMPLE)
        screen.button[0].click().run()
        self.assertEqual(len(screen.exception), 0)
        self.assertEqual(len(screen.metric), 3)
        self.assertEqual(screen.metric[0].value, "2,833,570,000원")
        self.assertEqual(len(screen.table), 1)
        self.assertTrue(any("출처" in block.label for block in screen.expander))
        self.assertTrue(any("차이율 =" in block.value for block in screen.caption))

        screen.text_area[0].set_value("  ")
        screen.button[0].click().run()
        self.assertTrue(any("비어" in block.value for block in screen.info))
        self.assertEqual(len(screen.metric), 0)

        screen.text_area[0].set_value("초콜릿 케이크 만드는 방법을 알려 주세요.")
        screen.button[0].click().run()
        self.assertTrue(any("서울 상권" in block.value for block in screen.info))
        self.assertEqual(len(screen.metric), 0)
        self.assertEqual(len(screen.exception), 0)
        self.chat.assert_not_called()

    def test_seoul_questions_with_adverbs_and_outside_cities_in_both_forms(self):
        screen = AppTest.from_file(str(app.Path(app.__file__)), default_timeout=30).run()
        for index, question in enumerate((
            "서울시 청파동 카페 매출을 반드시 확인해 주세요.",
            "서울특별시 청파동 지도를 반드시 보여 주세요.",
        )):
            screen.text_area[index].set_value(question)
            screen.button[index].click().run()
            self.assertFalse(screen.exception)
            if index == 0:
                self.assertEqual(len(screen.metric), 3)
            else:
                self.assertTrue(any("청파동 지도" in title.value for title in screen.subheader))
            screen.text_area[index].set_value(question + " 수원시와 비교해 주세요.")
            screen.button[index].click().run()
            self.assertFalse(screen.exception)
            expected = "서울 밖 지역의 지도 자료" if index == 1 else "서울 밖 지역의 자료"
            self.assertTrue(any(expected in note.value for note in screen.info))

    def test_review_fixes_are_visible_on_screen(self):
        screen = AppTest.from_file(str(app.Path(app.__file__)), default_timeout=30).run()
        for question, expected in (
            ("부산 사직동 카페 레시피를 알려 주세요.", "서울 밖"),
            ("2026년 2분기 없는동의 카페와 제과점 매출을 비교해 주세요.", "업종을 하나로"),
            ("2026년 4분기 청파동 카페 매출을 분석해 주세요.", "요청한 시점의 자료가 없습니다"),
        ):
            with self.subTest(question=question):
                screen.text_area[0].set_value(question)
                screen.button[0].click().run()
                self.assertEqual(len(screen.exception), 0)
                self.assertEqual(len(screen.metric), 0)
                self.assertTrue(any(expected in block.value for block in screen.info))
        screen.text_area[0].set_value("2024년 2분기는 참고만 하고, 2025년 4분기 청파동 카페 매출을 분석해 주세요.")
        screen.button[0].click().run()
        self.assertEqual(len(screen.exception), 0)
        self.assertEqual(len(screen.metric), 3)
        self.assertEqual(screen.metric[0].value, "2,833,570,000원")
        self.assertTrue(any("배경으로 언급한 시점" in block.value for block in screen.info))
        self.chat.assert_not_called()

    def test_sales_manufacturing_and_city_alias_notices_on_screen(self):
        screen = AppTest.from_file(str(app.Path(app.__file__)), default_timeout=30).run()
        screen.text_area[0].set_value("청파동에서 커피 매출이 어떤지 알려 주세요.")
        screen.button[0].click().run()
        self.assertEqual(len(screen.exception), 0)
        self.assertEqual(len(screen.metric), 3)
        for question, expected in (
            ("청파동 카페에서 딸기 스무디 만드는 법을 알려 주세요.", "서울 상권"),
            ("부산은 카페 창업에 어떤가요?", "서울 밖"),
        ):
            screen.text_area[0].set_value(question)
            screen.button[0].click().run()
            self.assertEqual(len(screen.exception), 0)
            self.assertEqual(len(screen.metric), 0)
            self.assertTrue(any(expected in block.value for block in screen.info))
        self.chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
