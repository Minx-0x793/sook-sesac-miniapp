"""서울시 공개 원본에서 앱에 필요한 같은 분기 자료만 추립니다.

실행: uv run python scripts/prepare_market_data.py
이미 받은 원본 사용: uv run python scripts/prepare_market_data.py --source-dir 원본폴더
"""

import argparse
import csv
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from zipfile import ZipFile

import requests

ROOT = Path(__file__).resolve().parents[1]
PERIOD = "20254"
ORIGINALS = {
    "sales": ("OA-22175", "sesac-seoul-sales-2025.zip"),
    "stores": ("OA-22172", "sesac-seoul-stores-2025.zip"),
    "population": ("OA-22178", "sesac-seoul-population-20254.csv"),
}
SOURCE_NAMES = {
    "sales": "서울시 상권분석서비스(추정매출-행정동)_2025년.zip",
    "stores": "서울시 상권분석서비스(점포-행정동)_2025년.zip",
    "population": "서울시 상권분석서비스(길단위인구-행정동).csv",
}


def read_rows(raw, compressed=False):
    if compressed:
        with ZipFile(io.BytesIO(raw)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if len(names) != 1:
                raise ValueError("원본 압축파일에 CSV가 하나 있어야 합니다.")
            raw = archive.read(names[0])
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return list(csv.DictReader(io.StringIO(raw.decode(encoding))))
        except UnicodeDecodeError:
            continue
    raise ValueError("원본 CSV의 한글 인코딩을 읽을 수 없습니다.")


def download(kind):
    dataset, _ = ORIGINALS[kind]
    if kind == "population":
        url = "https://datafile.seoul.go.kr/bigfile/iot/sheet/csv/download.do"
        params = {
            "infId": dataset, "infSeq": "2", "srvType": "S",
            "serviceKind": "0", "pageNo": "1", "ssUserId": "SAMPLE_VIEW",
            "strOrderby": "STDR_YYQU_CD DESC", "filterCol": "STDR_YYQU_CD",
            "txtFilter": PERIOD, "strWhere": "", "gridTotalCnt": "425",
        }
    else:
        url = "https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do"
        params = {"infId": dataset, "infSeq": "3", "seq": "7", "seqNo": ""}
    response = requests.post(url, data=params, timeout=(10, 60))
    response.raise_for_status()
    return response.content


def prepare(source_dir=None):
    originals = {}
    for kind, (_, filename) in ORIGINALS.items():
        raw = (source_dir / filename).read_bytes() if source_dir else download(kind)
        originals[kind] = raw

    markets = {}
    for kind in ("sales", "stores"):
        seen = set()
        for row in read_rows(originals[kind], compressed=True):
            if row["기준_년분기_코드"] != PERIOD:
                continue
            code, industry = row["행정동_코드"], row["서비스_업종_코드"]
            key = (code, industry)
            if key in seen:
                raise ValueError("같은 분기·행정동·업종의 자료가 중복됩니다.")
            seen.add(key)
            item = markets.setdefault(key, {
                "행정동_코드": code, "행정동_명": row["행정동_코드_명"],
                "업종_코드": industry, "업종_명": row["서비스_업종_코드_명"],
                "추정_매출": "", "전체_점포_수": "",
            })
            if kind == "sales":
                item["추정_매출"] = int(row["당월_매출_금액"])
            else:
                general = int(row["점포_수"])
                franchise = int(row["프랜차이즈_점포_수"])
                total = int(row["유사_업종_점포_수"])
                if general + franchise != total:
                    raise ValueError("원본의 전체 점포 수와 일반·가맹 점포 수 합이 다릅니다.")
                item["전체_점포_수"] = total
        if not seen:
            raise ValueError("선택한 분기의 매출 또는 점포 자료가 없습니다.")

    population = []
    seen = set()
    for row in read_rows(originals["population"]):
        if row["기준_년분기_코드"] != PERIOD:
            raise ValueError("유동 인구 원본의 기준 분기가 다릅니다.")
        code = row["행정동_코드"]
        if code in seen:
            raise ValueError("유동 인구 자료의 행정동이 중복됩니다.")
        seen.add(code)
        population.append({
            "행정동_코드": code, "유동_인구": int(row["총_유동인구_수"]),
        })
    if len(population) != 425:
        raise ValueError("유동 인구 원본 425개 행정동을 모두 받아야 합니다.")

    destination = ROOT / "data"
    destination.mkdir(exist_ok=True)
    outputs = {
        "markets.csv": sorted(markets.values(), key=lambda r: (r["행정동_코드"], r["업종_코드"])),
        "population.csv": sorted(population, key=lambda r: r["행정동_코드"]),
    }
    for filename, rows in outputs.items():
        with (destination / filename).open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    metadata = {
        "period": PERIOD,
        "collected_on": datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(),
        "provider": "서울신용보증재단 · 서울시 상권분석서비스",
        "market_rows": len(markets), "population_rows": len(population),
        "sources": {
            kind: {
                "url": f"https://data.seoul.go.kr/dataList/{dataset}/S/1/datasetView.do",
                "original_file": SOURCE_NAMES[kind],
                "original_sha256": hashlib.sha256(originals[kind]).hexdigest(),
            }
            for kind, (dataset, filename) in ORIGINALS.items()
        },
    }
    (destination / "sources.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(f"{PERIOD} 분기 상권 자료 {len(markets):,}행, 유동 인구 {len(population):,}행을 저장했습니다.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path)
    prepare(parser.parse_args().source_dir)
