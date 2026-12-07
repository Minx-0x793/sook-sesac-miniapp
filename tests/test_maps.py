"""지도 위치 조회, 예외 입력, 안전한 화면 구성과 기능 1 유지를 확인합니다."""

import copy
import json
import os
import re
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import app

MAP_QUESTION = "서울 용산구 청파동의 지도와 상권 위치를 보여 주세요."


def embedded_data(html):
    match = re.search(r'<script id="map-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(match[1])


class MapTests(unittest.TestCase):
    def setUp(self):
        self.chat_patch = patch("app.chat")
        self.chat = self.chat_patch.start()

    def tearDown(self):
        self.chat.assert_not_called()
        self.chat_patch.stop()

    def test_normal_question_uses_official_region_and_markets(self):
        report = app.feature_2(MAP_QUESTION)
        self.assertEqual(report["kind"], "map")
        self.assertEqual(report["region"]["code"], "11170555")
        self.assertEqual(report["region"]["district"], "용산구")
        self.assertEqual((report["region"]["x"], report["region"]["y"]), (197070, 449786))
        self.assertEqual({m["name"] for m in report["markets"]}, {"서울역 15번", "배문고등학교", "숙대입구", "만리시장"})
        self.assertTrue(all(m["region_code"] == "11170555" for m in report["markets"]))
        self.assertEqual(report["metadata"]["source_crs"], "EPSG:5181")

    def test_bare_region_does_not_require_an_industry(self):
        for question in ("청파동", "서울 용산구 청파동", "서울특별시 용산구 청파동"):
            with self.subTest(question=question):
                self.assertEqual(app.feature_2(question)["kind"], "map")

    def test_empty_input_and_unrelated_question_do_not_load_data(self):
        with patch("app.load_map_data") as data:
            for question in ("", "  ", "\n\t"):
                self.assertIn("비어", app.feature_2(question)["message"])
            report = app.feature_2("초콜릿 케이크 만드는 방법을 알려 주세요.")
            self.assertIn("지도와 상권", report["message"])
            self.assertIn("예:", report["message"])
            data.assert_not_called()

    def test_unavailable_ambiguous_or_multiple_regions_are_not_guessed(self):
        for question in (
            "서울 없는동의 지도를 보여 주세요.", "신사동 지도", "서울 강남구 청파동 지도",
            "청파동과 한남동의 지도를 보여 주세요.", "서울 지도",
        ):
            with self.subTest(question=question):
                self.assertEqual(app.feature_2(question)["kind"], "notice")
        report = app.feature_2("서울 강남구 신사동 지도")
        self.assertEqual(report["region"]["district"], "강남구")

    def test_non_seoul_region_with_same_name_is_rejected_before_loading(self):
        with patch("app.load_map_data") as data:
            self.assertIn("서울 밖", app.feature_2("부산 사직동의 지도와 상권 위치를 보여 주세요.")["message"])
            data.assert_not_called()

    def test_missing_data_is_reported_without_fake_locations(self):
        with patch("app.load_map_data", side_effect=OSError()):
            self.assertIn("불러오지 못", app.feature_2(MAP_QUESTION)["message"])
        dataset = copy.deepcopy(app.load_map_data())
        dataset["markets"] = []
        with patch("app.load_map_data", return_value=dataset):
            report = app.feature_2(MAP_QUESTION)
        self.assertEqual(report["kind"], "map")
        self.assertEqual(report["markets"], [])
        self.assertEqual(report["region"]["name"], "청파동")

    def test_embedded_map_keeps_center_markets_and_provider_attribution(self):
        report = app.feature_2(MAP_QUESTION)
        html = app.build_map_html(report)
        payload = embedded_data(html)
        self.assertEqual(payload["region"], report["region"])
        self.assertEqual(payload["markets"], report["markets"])
        self.assertIn("https://tile.openstreetmap.org/", html)
        self.assertIn("https://www.openstreetmap.org/copyright", html)
        self.assertIn("EPSG:5181", html)
        self.assertIn("상권 표시는 유지", html)

    def test_source_names_are_data_and_cannot_break_out_of_json(self):
        report = copy.deepcopy(app.feature_2(MAP_QUESTION))
        malicious = '</script><img src=x onerror="alert(1)">'
        report["markets"][0]["name"] = malicious
        html = app.build_map_html(report)
        self.assertNotIn(malicious, html)
        self.assertEqual(embedded_data(html)["markets"][0]["name"], malicious)
        self.assertIn("tooltip.textContent = market.name", html)

    def test_official_snapshot_has_unique_connected_locations(self):
        data = app.load_map_data()
        self.assertEqual(len(data["regions"]), 425)
        self.assertEqual(len(data["markets"]), 1650)
        codes = {r["code"] for r in data["regions"]}
        self.assertEqual(len(codes), 425)
        self.assertEqual(len({m["code"] for m in data["markets"]}), 1650)
        self.assertTrue(all(m["region_code"] in codes for m in data["markets"]))


class MapScreenTests(unittest.TestCase):
    def test_map_inputs_and_feature_one_results_are_independent(self):
        with patch.dict(os.environ, {"UPSTAGE_API_KEY": ""}), patch("dotenv.load_dotenv"), patch("solar.chat") as chat:
            screen = AppTest.from_file(str(app.Path(app.__file__)), default_timeout=30).run()
            screen.text_area[0].set_value(app.QUESTION_EXAMPLE)
            screen.button[0].click().run()
            first_values = [metric.value for metric in screen.metric]
            self.assertEqual(len(first_values), 3)

            screen.text_area[1].set_value(MAP_QUESTION)
            screen.button[1].click().run()
            self.assertEqual(len(screen.exception), 0)
            self.assertEqual([metric.value for metric in screen.metric], first_values)
            frames = screen.get("iframe")
            self.assertEqual(len(frames), 1)
            payload = embedded_data(frames[0].proto.srcdoc)
            self.assertEqual(payload["region"]["name"], "청파동")
            self.assertEqual(len(payload["markets"]), 4)
            self.assertTrue(any("대표 위치" in item.value for item in screen.caption))

            for question, expected in (("", "비어"), ("초콜릿 케이크 만드는 방법을 알려 주세요.", "지도와 상권"), ("없는동 지도", "자료가 없습니다")):
                screen.text_area[1].set_value(question)
                screen.button[1].click().run()
                self.assertEqual(len(screen.exception), 0)
                self.assertEqual(len(screen.get("iframe")), 0)
                self.assertEqual([metric.value for metric in screen.metric], first_values)
                self.assertTrue(any(expected in item.value for item in screen.info))
            chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
