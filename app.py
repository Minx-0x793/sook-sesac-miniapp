# 서울 상권 도우미: 공개 통계로 계산하고 Solar로 검토 항목의 순서를 정합니다.
# 실행: uv run streamlit run app.py
# "바꿀 자리" 주석 세 곳을 내 주제에 맞게 바꿉니다.
import csv
import json
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from openai import APIError, APIStatusError
from pydantic import BaseModel, Field
import streamlit as st
from dotenv import load_dotenv

from solar import chat

# 바꿀 자리: SYSTEM_PROMPT 와 생성 파라미터
SYSTEM_PROMPT = """서울에서 창업 입지를 비교하는 사람이 읽을 순서대로 검토_문장의 코드를 정렬한다.
두 행정동의 비교 수치를 먼저 배치한다. 매출과 점포 수를 함께 읽게 하고 유동 인구 바로 뒤에는 그 지표의 해석 한계를 둔다.
비교 수치가 없는 항목은 비교 가능한 항목 뒤에 두고, 현장 확인 등 창업 검토 조언은 마지막에 둔다.
입력에 있는 코드만 각각 한 번씩 사용한다. 수치나 문장을 새로 작성하지 않는다.
priority에는 검토 문장의 코드를 읽을 순서대로 담는다."""
MODEL = "solar-mini-4-5"
TEMPERATURE = 0.1
MAX_TOKENS = 96

KEY_HELP = ".env 파일에 UPSTAGE_API_KEY=키 한 줄을 적고 저장합니다. 배포한 앱은 Streamlit Secrets 에 같은 이름으로 넣습니다."
DATA_DIR = Path(__file__).resolve().parent / "data"
QUESTION_EXAMPLE = "서울 용산구 청파동에 무인 카페를 열면 어떨까요? 다른 상권 한 곳과 비교해 주세요."
TOPIC_HELP = "서울 상권·창업·지역 지도를 돕는 앱입니다. 상권 분석은 서울의 행정동과 업종을 함께 적어 주세요. 예: " + QUESTION_EXAMPLE
INDUSTRY_HELP = "조회할 업종을 하나로 확인할 수 없거나 해당 업종 자료가 없습니다. 카페·제과점·편의점 등 업종 하나를 적어 주세요. " + TOPIC_HELP
DISTRICTS = dict(zip(
    "11110 11140 11170 11200 11215 11230 11260 11290 11305 11320 11350 11380 11410 11440 11470 11500 11530 11545 11560 11590 11620 11650 11680 11710 11740".split(),
    "종로구 중구 용산구 성동구 광진구 동대문구 중랑구 성북구 강북구 도봉구 노원구 은평구 서대문구 마포구 양천구 강서구 구로구 금천구 영등포구 동작구 관악구 서초구 강남구 송파구 강동구".split(),
))
INDUSTRY_ALIASES = {
    "카페": "커피-음료", "커피숍": "커피-음료", "커피": "커피-음료",
    "빵집": "제과점", "베이커리": "제과점", "치킨집": "치킨전문점",
    "한식당": "한식음식점", "중식당": "중식음식점", "중국집": "중식음식점",
    "일식당": "일식음식점", "분식집": "분식전문점", "미용실": "미용실",
    "편의점": "편의점", "세탁소": "세탁소", "피시방": "PC방", "PC방": "PC방",
}


class ReviewOrder(BaseModel):
    """이번 상권 분석에서 보여 줄 검토 문장의 순서."""

    priority: list[Literal["sales", "stores", "population", "population_limit", "review"]] = Field(
        description="입력에 포함된 검토 코드만 각각 한 번씩 읽을 순서대로 나열합니다."
    )


@lru_cache(maxsize=1)
def load_market_data():
    """앱에 동봉한 공식 자료를 읽으며 빈 수치는 0으로 바꾸지 않습니다."""
    metadata = json.loads((DATA_DIR / "sources.json").read_text(encoding="utf-8"))
    with (DATA_DIR / "population.csv").open(encoding="utf-8", newline="") as source:
        population = {r["행정동_코드"]: int(r["유동_인구"]) for r in csv.DictReader(source)}
    with (DATA_DIR / "markets.csv").open(encoding="utf-8", newline="") as source:
        rows = []
        for row in csv.DictReader(source):
            rows.append({
                "code": row["행정동_코드"], "name": row["행정동_명"],
                "district": DISTRICTS[row["행정동_코드"][:5]],
                "industry": row["업종_명"], "industry_code": row["업종_코드"],
                "sales": int(row["추정_매출"]) if row["추정_매출"] else None,
                "stores": int(row["전체_점포_수"]) if row["전체_점포_수"] else None,
                "population": population.get(row["행정동_코드"]),
                "period": metadata["period"],
            })
    if len(rows) != metadata["market_rows"] or len(population) != metadata["population_rows"]:
        raise ValueError("상권 자료의 행 수가 출처 기록과 다릅니다.")
    return metadata, rows


def notice(message):
    return {"kind": "notice", "message": message}


def find_regions(question, rows):
    """동명이 있는 행정동은 앞에 적힌 자치구로 구별합니다."""
    regions = {row["code"]: row for row in rows}
    names = {row["name"] for row in regions.values()}
    named_dongs = re.findall(r"(?:^|[\s,(])([가-힣0-9·.]+동)(?=에서|에|의|과|와|을|를|은|는|[\s,?!.]|$)", question)
    unknown = set(named_dongs) - names - {"유동", "이동", "활동", "변동", "자동"}
    if unknown:
        raise ValueError("조회할 행정동 자료가 없습니다: " + ", ".join(sorted(unknown)) + ". 서울의 행정동 이름을 확인해 주세요.")
    found = []
    district_mentions = [
        (match.start(), district)
        for district in DISTRICTS.values()
        for match in re.finditer(re.escape(district), question)
    ]
    pattern = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    for match in re.finditer(pattern, question):
        preceding = [(pos, name) for pos, name in district_mentions if pos < match.start()]
        district = max(preceding)[1] if preceding else None
        candidates = [r for r in regions.values() if r["name"] == match.group()]
        if district:
            candidates = [r for r in candidates if r["district"] == district]
        if len(candidates) != 1:
            choices = ", ".join(sorted({r["district"] for r in regions.values() if r["name"] == match.group()}))
            raise ValueError(f"{match.group()}의 자치구를 확인해 주세요. 해당 동의 자치구: {choices}.")
        if candidates[0]["code"] not in found:
            found.append(candidates[0]["code"])
    return found


def find_industry(question, rows):
    industries = {r["industry"] for r in rows}
    found = {name for name in industries if name in question}
    found.update(name for alias, name in INDUSTRY_ALIASES.items() if alias in question and name in industries)
    return next(iter(found)) if len(found) == 1 else None


def is_recipe_request(question):
    """제품명 대신 레시피·조리·제조 방법을 요청하는 표현을 확인합니다."""
    # 계획서 작성은 상권 앱 이용 질문으로 유지합니다.
    question = re.sub(r"(?:(?:창업|사업)\s*)?계획서(?:을|를)?\s*만드는\s*(?:법|방법)", "", question)
    return bool(re.search(r"레시피|(?:조리|제조)\s*(?:법|방법)|만드는\s*(?:법|방법)", question))


def is_outside_seoul(question):
    """서울 밖 지역의 정식 이름·약칭·조사·붙여 쓴 구·군을 확인합니다."""
    region_names = r"부산|인천|대구|광주|대전|울산|세종|제주|경기도|강원도|충청북도|충청남도|충북|충남|전라북도|전라남도|전북|전남|경상북도|경상남도|경북|경남"
    # '시'로 끝나는 일반 단어(반드시 등)와 구별하기 위해 실제 시 이름을 사용합니다.
    cities = (
        r"수원|용인|고양|화성|성남|부천|남양주|안산|평택|안양|시흥|파주|김포|의정부|"
        r"하남|광명|군포|양주|오산|이천|안성|구리|포천|의왕|여주|동두천|과천|"
        r"춘천|원주|강릉|동해|태백|속초|삼척|청주|충주|제천|천안|공주|보령|아산|서산|논산|계룡|당진|"
        r"전주|군산|익산|정읍|남원|김제|목포|여수|순천|나주|광양|포항|경주|김천|안동|구미|영주|영천|"
        r"상주|문경|경산|창원|진주|통영|사천|김해|밀양|거제|양산|서귀포"
    )
    suffix = r"(?:광역시|특별자치시|특별자치도|특별시|도|시)?"
    ending = r"(?:[\s,.?!()]|$|(?:에서|에|의|과|와|은|는|도|을|를|이|가)(?=[\s,.?!()]|$))"
    boundary = r"(?=" + ending + r"|[가-힣]+(?:구|군)(?=" + ending + r"))"
    outside = rf"(?:(?:{region_names}){suffix}|(?:{cities})시)"
    return bool(re.search(r"(?<![가-힣])" + outside + boundary, question))


def find_requested_periods(question, today=None):
    """명시적인 참고·배경 시점은 제외하고 실제 요청의 연·분기를 묶습니다."""
    today = today or datetime.now(ZoneInfo("Asia/Seoul")).date()
    pattern = (
        r"(?:(?P<year>(?<!\d)\d{4})\s*년|(?P<relative_year>올해|작년|지난해|전년|내년))"
        r"(?:\s*(?:의\s*)?(?:(?P<quarter>[1-4])\s*분기|(?P<same_quarter>같은\s*분기)))?"
        r"|(?P<quarter_only>(?<!\d)[1-4])\s*분기"
    )
    mentions = list(re.finditer(pattern, question))
    periods = []
    interpretations = []
    ignored_background = False
    anchor_year, anchor_quarter = None, None
    for index, match in enumerate(mentions):
        end = mentions[index + 1].start() if index + 1 < len(mentions) else len(question)
        following = re.split(r"[.!?\n;]", question[match.end():end], maxsplit=1)[0]
        preceding = re.split(r"[.!?\n;,]", question[:match.start()])[-1]
        # 참고만 하거나 읽은 기사, 과거 개업일 등은 분석 대상 시점이 아닙니다.
        background_after = re.search(r"참고만|배경(?:으로|입니다|이고)|예시(?:로|입니다|이고)|읽었|봤|보았|창업했|개업했|오픈했|문을\s*열었", following)
        background_before = re.search(r"(?:참고용|배경|예시)(?:\s*시점)?\s*[:：]?\s*$", preceding)
        request_action = re.search(r"(?:분석|조회|비교|검토|확인)(?:해|하|을|를)|알려|보여", following)
        if background_before or (background_after and (request_action is None or background_after.start() < request_action.start())):
            ignored_background = True
            continue

        year = int(match["year"]) if match["year"] else None
        quarter_text = match["quarter"] or match["quarter_only"]
        quarter = int(quarter_text) if quarter_text else None
        if match["relative_year"]:
            offsets = {"올해": 0, "작년": -1, "지난해": -1, "전년": -1, "내년": 1}
            # 앞에 분석 시점이 있으면 그 시점의 전년, 없으면 서울 기준 현재 연도입니다.
            reference_year = today.year if match["relative_year"] == "올해" else anchor_year or today.year
            year = reference_year + offsets[match["relative_year"]]
        if match["same_quarter"]:
            quarter = anchor_quarter or (today.month - 1) // 3 + 1
        if match["relative_year"]:
            basis = (f"앞서 요청한 {reference_year}년" if anchor_year and match["relative_year"] != "올해"
                     else f"질문일의 서울 기준 연도({today.year}년)")
            resolved = f"{year}년" + (f" {quarter}분기" if quarter else "")
            detail = f"‘{match.group().strip()}’의 기준은 {basis}이며, 조회 시점은 {resolved}입니다."
            if match["same_quarter"] and anchor_quarter is None:
                detail += f" ‘같은 분기’의 기준은 질문일의 {quarter}분기입니다."
            interpretations.append(detail)
        if match["quarter_only"]:
            year = anchor_year
        requested = (year, quarter)
        if requested not in periods:
            periods.append(requested)
        anchor_year = year or anchor_year
        anchor_quarter = quarter or anchor_quarter
    return periods, ignored_background, interpretations


def period_notice(question, available_period):
    periods, ignored_background, notes = find_requested_periods(question)
    available = (int(available_period[:4]), int(available_period[-1]))
    unavailable = [
        (year, quarter) for year, quarter in periods
        if (year is not None and year != available[0]) or (quarter is not None and quarter != available[1])
    ]
    if unavailable:
        labels = [
            (f"{year}년 " if year is not None else "") + (f"{quarter}분기" if quarter is not None else "")
            for year, quarter in unavailable
        ]
        message = f"요청한 시점의 자료가 없습니다: {', '.join(label.strip() for label in labels)}. 현재는 {available[0]}년 {available[1]}분기 자료만 제공합니다."
        return " ".join([message, *notes]), []
    if ignored_background:
        notes.append("참고용·배경으로 언급한 시점은 분석 대상에서 제외했습니다. 분석에 사용한 시점은 위 기준 분기입니다.")
    return None, notes


def compare_values(target, other):
    comparisons = []
    for key, label, unit in (
        ("sales", "분기 추정 매출", "원"),
        ("stores", "동일 업종 전체 점포 수", "개"),
        ("population", "행정동 전체 유동 인구 지표", "명"),
    ):
        left, right = target[key], other[key]
        difference = left - right if left is not None and right is not None else None
        percentage = difference / right * 100 if difference is not None and right != 0 else None
        comparisons.append({
            "key": key, "label": label, "unit": unit, "target": left, "other": right,
            "difference": difference, "percentage": percentage,
        })
    return comparisons


def format_value(value, unit):
    return "자료 없음" if value is None else f"{value:,.0f}{unit}"


def build_insights(target, other, comparisons):
    insights = {}
    for item in comparisons:
        code, label, unit = item["key"], item["label"], item["unit"]
        difference = item["difference"]
        if difference is None:
            insights[code] = f"{label}은 한쪽 이상의 자료가 없어 차이를 계산할 수 없습니다."
            continue
        direction = "많습니다" if difference > 0 else "적습니다" if difference < 0 else "같습니다"
        insights[code] = f"{target['name']} · {label}: {format_value(target[code], unit)}. {other['name']}과 비교하면 {format_value(abs(difference), unit)} {direction}."
    insights["review"] = (
        "매출 총액은 지역 규모의 영향을 받으므로 점포 수와 함께 살펴보세요. "
        "이 통계만으로 신규 가게의 매출이나 이익을 예측할 수 없으며 임대료·운영비·현장 수요를 추가로 확인해야 합니다."
    )
    insights["population_limit"] = (
        "유동 인구는 행정동 전체의 길단위 인구 지표이며 해당 업종 고객 수나 가게 방문자 수가 아닙니다. "
        "원자료의 총 유동 인구 수를 그대로 표시하며 일평균 또는 중복 없는 방문자 수로 환산하지 않습니다."
    )
    return insights


# 바꿀 자리: 기능 함수 두 자리. 기능 1은 상권 분석입니다. 기능 2는 이 아래에 만듭니다
def feature_1(text, use_solar=True):
    question = text.strip()
    if not question:
        return notice("입력 칸이 비어 있습니다. 지역과 업종을 적은 뒤 다시 누르세요.")
    if is_outside_seoul(question):
        return notice("서울 밖 지역의 자료는 제공하지 않습니다. " + TOPIC_HELP)
    if is_recipe_request(question):
        return notice(TOPIC_HELP)

    metadata, rows = load_market_data()
    industry = find_industry(question, rows)
    if industry is None:
        return notice(INDUSTRY_HELP)
    period = metadata["period"]
    time_message, period_notes = period_notice(question, period)
    if time_message:
        return notice(time_message)
    try:
        regions = find_regions(question, rows)
    except ValueError as error:
        return notice(str(error))
    if not regions:
        return notice("조회할 서울 행정동을 찾지 못했습니다. 자치구와 행정동 이름을 확인해 주세요. " + TOPIC_HELP)
    if len(regions) > 2:
        return notice("한 번에 기준 행정동 한 곳과 비교 행정동 한 곳을 적어 주세요.")
    target = next((r for r in rows if r["code"] == regions[0] and r["industry"] == industry), None)
    if target is None:
        return notice("요청한 행정동·업종의 자료가 없습니다. 다른 행정동이나 업종으로 확인해 주세요.")
    candidates = [r for r in rows if r["code"] != target["code"] and r["industry"] == industry and r["period"] == target["period"]]
    if len(regions) == 2:
        candidates = [r for r in candidates if r["code"] == regions[1]]
        comparison_reason = "질문에 적힌 두 번째 행정동을 비교 대상으로 선택했습니다."
    else:
        same_district = [r for r in candidates if r["district"] == target["district"]]
        if same_district:
            candidates = same_district
        candidates.sort(key=lambda r: (
            abs(r["stores"] - target["stores"]) if r["stores"] is not None and target["stores"] is not None else float("inf"),
            r["code"],
        ))
        scope = "같은 자치구" if same_district else "서울 전체"
        comparison_reason = f"{scope}의 같은 업종 중 전체 점포 수 차이가 가장 작은 행정동을 골랐습니다(동률이면 행정동 코드순)."
    other = candidates[0] if candidates else None
    limitations = [
        f"{period[:4]}년 {period[-1]}분기 고정 자료입니다. 최신 현황이나 실시간 매출을 뜻하지 않습니다.",
        "비교 공간 단위는 행정동입니다. 개별 골목상권이나 가게의 실적과 다릅니다.",
    ]
    limitations.extend(period_notes)
    if any(word in question for word in ("무인", "애견", "스터디", "키즈")):
        limitations.append(f"요청한 세부 운영 형태를 구분한 자료가 없어 '{industry}' 전체 업종 자료를 대신 사용합니다. 무인 점포만의 매출·점포 수로 해석할 수 없습니다.")
    missing = [label for key, label in (("sales", "매출"), ("stores", "점포 수"), ("population", "유동 인구")) if target[key] is None or (other is not None and other[key] is None)]
    if missing:
        limitations.append(", ".join(missing) + "은 일부 자료가 없어 해당 차이를 계산하지 않습니다.")
    comparisons = compare_values(target, other) if other else []
    if other:
        insights = build_insights(target, other, comparisons)
    else:
        limitations.append("같은 업종·분기의 비교 상권 자료가 없어 수치 차이를 계산하지 않습니다.")
        insights = {"review": "현재 조회한 수치를 참고하되 비교 자료를 추가로 확보한 뒤 창업 입지를 검토해 주세요."}

    solar_status = "기본 검토 순서로 표시합니다."
    if use_solar and os.getenv("UPSTAGE_API_KEY"):
        try:
            order = chat([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"검토_문장": insights}, ensure_ascii=False)},
            ], schema=ReviewOrder, model=MODEL, temperature=TEMPERATURE, max_tokens=MAX_TOKENS)
            priority = order.priority
            if len(priority) != len(insights) or set(priority) != set(insights):
                raise ValueError("검토 코드가 일치하지 않습니다.")
            insights = {code: insights[code] for code in priority}
            solar_status = "Solar가 검토 항목의 우선순위를 정했습니다."
        except APIError as error:
            solar_status = error_text(error) + " 수치와 기본 검토 결과는 계속 제공합니다."
        except ValueError:
            solar_status = "AI 검토 순서를 확인할 수 없어 기본 검토 순서로 표시합니다."
    return {
        "kind": "analysis", "metadata": metadata, "target": target, "other": other,
        "comparisons": comparisons, "comparison_reason": comparison_reason,
        "limitations": limitations, "insights": list(insights.values()), "solar_status": solar_status,
    }


@lru_cache(maxsize=1)
def load_map_data():
    data = json.loads((DATA_DIR / "map_locations.json").read_text(encoding="utf-8"))
    if data["metadata"]["source_crs"] != "EPSG:5181":
        raise ValueError("지원하지 않는 지도 좌표계입니다.")
    if len(data["regions"]) != data["metadata"]["region_count"] or len(data["markets"]) != data["metadata"]["market_count"]:
        raise ValueError("지도 자료의 행 수가 출처 기록과 다릅니다.")
    for point in data["regions"] + data["markets"]:
        if not (170000 < point["x"] < 230000 and 420000 < point["y"] < 480000):
            raise ValueError("서울 범위의 정상 지도 좌표가 아닙니다.")
    for region in data["regions"]:
        region["district"] = DISTRICTS[region["code"][:5]]
    return data


def feature_2(text):
    """행정동 중심과 해당 동의 공식 상권 대표 위치를 조회합니다."""
    question = text.strip()
    help_text = "서울 지역의 지도와 상권 위치를 보여 드립니다. 예: 서울 용산구 청파동의 지도와 상권 위치를 보여 주세요."
    if not question:
        return notice("지도 입력 칸이 비어 있습니다. 서울의 자치구와 행정동을 적어 주세요.")
    if is_outside_seoul(question):
        return notice("서울 밖 지역의 지도 자료는 제공하지 않습니다. " + help_text)
    bare_region = re.fullmatch(r"(?:서울(?:특별시|시)?\s*)?(?:[가-힣]+구\s*)?[가-힣0-9·.]+동", question)
    if re.search(r"레시피|조리법|만드는\s*(법|방법)", question) or (not bare_region and not re.search(r"지도|상권|위치|맵", question)):
        return notice(help_text)
    try:
        data = load_map_data()
    except (OSError, ValueError, KeyError, TypeError):
        return notice("지도 위치 자료를 불러오지 못했습니다. 데이터 파일을 확인한 뒤 다시 눌러 주세요.")
    try:
        region_codes = find_regions(question, data["regions"])
    except ValueError as error:
        return notice(str(error))
    if len(region_codes) != 1:
        return notice("지도에서 볼 서울 행정동 한 곳을 정확히 적어 주세요. " + help_text)
    region = next(r for r in data["regions"] if r["code"] == region_codes[0])
    markets = [m for m in data["markets"] if m["region_code"] == region["code"]]
    return {"kind": "map", "region": region, "markets": markets, "metadata": data["metadata"]}


def build_map_html(report):
    # 외부 자료는 JSON과 텍스트로만 전달하며 HTML·스크립트로 해석하지 않습니다.
    payload = json.dumps({"region": report["region"], "markets": report["markets"]}, ensure_ascii=False, allow_nan=False)
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    template = (Path(__file__).resolve().parent / "templates" / "market_map.html").read_text(encoding="utf-8")
    return template.replace("__MAP_DATA__", payload)


def show_map(report):
    if report["kind"] == "notice":
        st.info(report["message"])
        return
    region = report["region"]
    st.subheader(f"{region['district']} {region['name']} 지도")
    st.caption("표시는 상권의 대표 위치이며 경계를 뜻하지 않습니다. 점을 누르면 상권 이름과 유형을 볼 수 있습니다.")
    if not report["markets"]:
        st.info("이 행정동에 연결된 상권 위치 자료가 없습니다. 행정동 중심만 표시합니다.")
    try:
        st.iframe(build_map_html(report), height=620, alt=f"{region['district']} {region['name']} 지도와 상권 위치")
    except (OSError, ValueError, KeyError, TypeError):
        st.error("지도 화면을 만들지 못했습니다. 지도 자료와 화면 파일을 확인해 주세요.")
        return
    if report["markets"]:
        st.dataframe([{"상권 이름": m["name"], "유형": m["type"], "상권 코드": m["code"]} for m in report["markets"]], hide_index=True)
    with st.expander("지도 출처와 기준"):
        st.write(f"{report['metadata']['provider']} · 위치 자료 수집일: {report['metadata']['collected_on']}")
        st.write(report["metadata"]["reference_date"])
        st.markdown(f"[행정동 중심 자료]({report['metadata']['sources']['regions']['url']}) · [상권 위치 자료]({report['metadata']['sources']['markets']['url']})")
        st.write("배경 지도: OpenStreetMap. 지도·상권 위치는 업종별 매출 자료와 별도로 제공됩니다.")


def error_text(error):
    # 호출 실패를 상태 코드별 한글 안내로 바꿉니다
    if isinstance(error, APIStatusError):
        code = error.status_code
        if code == 401:
            return "키가 맞지 않습니다(401). .env 의 UPSTAGE_API_KEY 를 확인합니다. 배포한 앱은 Streamlit Secrets 를 확인합니다."
        if code == 403:
            return "이 키로는 호출할 수 없습니다(403). Upstage Console 에서 크레딧을 확인합니다."
        if code == 429:
            return "요청이 많아 잠시 막혔습니다(429). 잠시 뒤 다시 누릅니다."
        return f"Solar 가 답하지 못했습니다(상태 코드 {code}). 잠시 뒤 다시 누릅니다."
    return "Solar 에 연결하지 못했습니다. 인터넷 연결을 확인하고 다시 누릅니다."


def run_feature(feature, *inputs):
    try:
        with st.spinner("공개 상권 자료를 조회하고 비교하고 있습니다"):
            return feature(*inputs)
    except (OSError, KeyError, ValueError, TypeError):
        st.error("상권 자료를 읽을 수 없습니다. 앱의 데이터 파일과 출처 기록을 확인해 주세요. 수치를 임의로 생성하지 않았습니다.")
    return None


def show_analysis(report):
    if report["kind"] == "notice":
        st.info(report["message"])
        return
    target, other = report["target"], report["other"]
    period = target["period"]
    st.subheader(f"{target['district']} {target['name']} · {target['industry']}")
    st.caption(f"기준: {period[:4]}년 {period[-1]}분기 · 공간 단위: 행정동 · 수집일: {report['metadata']['collected_on']}")
    for limitation in report["limitations"]:
        st.info(limitation)
    columns = st.columns(3)
    for column, key, label, unit in zip(
        columns, ("sales", "stores", "population"),
        ("분기 추정 매출", "동일 업종 전체 점포 수", "행정동 전체 유동 인구 지표"), ("원", "개", "명"),
    ):
        column.metric(label, format_value(target[key], unit))
    if other:
        st.subheader(f"비교: {other['district']} {other['name']}")
        st.caption(report["comparison_reason"] + " 같은 분기·업종·공간 단위를 비교합니다.")
        target_label = f"{target['district']} {target['name']}"
        other_label = f"{other['district']} {other['name']}"
        st.table([{
            "지표": item["label"],
            target_label: format_value(item["target"], item["unit"]),
            other_label: format_value(item["other"], item["unit"]),
            "차이(기준 − 비교)": format_value(item["difference"], item["unit"]),
            "차이율": f"{item['percentage']:+.1f}%" if item["percentage"] is not None else "계산 불가",
        } for item in report["comparisons"]])
        st.caption("차이 = 기준 행정동 수치 − 비교 행정동 수치 · 차이율 = 차이 ÷ 비교 행정동 수치 × 100. 비교값이 0이거나 자료가 없으면 차이율을 계산하지 않습니다.")
    st.subheader("창업 검토")
    for insight in report["insights"]:
        st.write("• " + insight)
    st.caption(report["solar_status"])
    with st.expander("데이터 출처와 지표 정의", expanded=True):
        st.write(report["metadata"]["provider"])
        for key, title in (("sales", "추정매출-행정동"), ("stores", "점포-행정동"), ("population", "길단위인구-행정동")):
            st.markdown(f"[{title}]({report['metadata']['sources'][key]['url']}) · 기준: {period[:4]}년 {period[-1]}분기")
        st.write("매출: 원자료 '당월_매출_금액'의 분기 합계(원). 점포 수: 원자료 '유사_업종_점포_수'(개), 일반 점포와 프랜차이즈의 합. 유동 인구: 원자료 '총_유동인구_수'(명), 행정동 전체의 길단위 인구 지표.")
        st.write("자료가 없는 값은 '자료 없음'으로 표시하며 0으로 바꾸거나 추정하지 않습니다.")

# 바꿀 자리: 화면 글(탭 제목, 제목, 설명, 입력 칸 이름, 버튼 글자, 안내 문장)
def main():
    load_dotenv(".env", override=True)
    st.set_page_config(page_title="서울 창업 상권 비교", layout="wide")
    st.title("서울 창업 상권 비교")
    st.write("서울의 행정동과 업종을 질문하면 공개 매출·점포 수·유동 인구를 조회하고 다른 행정동과 비교합니다.")
    st.caption("현재 제공 자료: 2025년 4분기. 최신 현황과 차이가 있을 수 있습니다.")
    with st.expander("질문 예시와 지원 범위"):
        st.write(QUESTION_EXAMPLE)
        st.write("비교 지역을 직접 정할 수 있습니다. 예: 서울 용산구 청파동과 한남동의 카페 상권을 비교해 주세요.")
        st.write("자치구와 행정동 이름, 업종 하나를 적어 주세요. 별도 비교 지역이 없으면 점포 수 규모가 비슷한 행정동을 고릅니다.")
        st.write("무인 등 세부 운영 형태는 분리하지 않은 업종 전체 자료로 안내합니다.")
    with st.form("market_question"):
        text = st.text_area("창업을 검토할 서울 행정동과 업종", placeholder=QUESTION_EXAMPLE, max_chars=2000)
        submitted = st.form_submit_button("다른 동네와 상권 비교하기", type="primary")
    if submitted:
        # 빈 입력과 지원하지 않는 질문은 Solar를 호출하지 않습니다.
        st.session_state["analysis"] = run_feature(feature_1, text)
    if st.session_state.get("analysis"):
        show_analysis(st.session_state["analysis"])

    st.divider()
    st.header("행정동별 상권 지도")
    st.write("서울의 행정동을 입력하면 외부 지도 위에 공식 상권 위치를 표시합니다.")
    with st.form("map_question"):
        map_text = st.text_area("지도에서 살펴볼 서울 행정동", placeholder="서울 용산구 청파동의 지도와 상권 위치를 보여 주세요.", max_chars=1000)
        map_submitted = st.form_submit_button("상권 위치 보기")
    if map_submitted:
        st.session_state["map_result"] = feature_2(map_text)
    if st.session_state.get("map_result"):
        show_map(st.session_state["map_result"])


if __name__ == "__main__":
    main()
