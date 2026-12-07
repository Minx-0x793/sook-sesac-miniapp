"""서울시 공개 행정동·상권 위치 CSV를 지도용 자료로 추립니다.

실행: uv run python scripts/prepare_map_data.py
이미 받은 CSV 사용: uv run python scripts/prepare_map_data.py --source-dir 원본폴더
"""

import argparse
import csv
import hashlib
import io
import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

DATASETS = {"regions": "OA-22160", "markets": "OA-15560"}
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "map_locations.json"


def read_source(dataset, source_dir):
    if source_dir:
        raw = (source_dir / f"{dataset}-map.csv").read_bytes()
    else:
        response = requests.post(
            "https://datafile.seoul.go.kr/bigfile/iot/sheet/csv/download.do",
            data={
                "infId": dataset, "infSeq": "1", "srvType": "S", "serviceKind": "0",
                "pageNo": "1", "ssUserId": "SAMPLE_VIEW", "strWhere": "",
                "strOrderby": "", "filterCol": "", "txtFilter": "",
            }, timeout=(10, 45),
        )
        response.raise_for_status()
        raw = response.content
    for encoding in ("utf-8-sig", "cp949"):
        try:
            rows = list(csv.DictReader(io.StringIO(raw.decode(encoding))))
            return raw, rows
        except UnicodeDecodeError:
            continue
    raise ValueError("지도 원본의 한글 인코딩을 읽을 수 없습니다.")


def coordinates(row):
    x, y = float(row["엑스좌표_값"]), float(row["와이좌표_값"])
    if not math.isfinite(x) or not math.isfinite(y) or not (170000 < x < 230000 and 420000 < y < 480000):
        raise ValueError("서울 범위의 정상 좌표가 아닙니다.")
    return {"x": x, "y": y}


def prepare(source_dir=None):
    originals = {kind: read_source(dataset, source_dir) for kind, dataset in DATASETS.items()}
    regions = [{
        "code": r["행정동_코드"], "name": r["행정동_명"], **coordinates(r),
    } for r in originals["regions"][1]]
    markets = [{
        "code": r["상권_코드"], "name": r["상권_코드_명"], "type": r["상권_구분_코드_명"],
        "region_code": r["행정동_코드"], "district": r["자치구_코드_명"], **coordinates(r),
    } for r in originals["markets"][1]]
    region_codes = {r["code"] for r in regions}
    if len(region_codes) != 425 or len(regions) != 425:
        raise ValueError("행정동 425곳의 고유한 중심 좌표가 필요합니다.")
    if len({r["code"] for r in markets}) != len(markets) or not markets:
        raise ValueError("상권 위치가 비어 있거나 상권 코드가 중복됩니다.")
    if any(m["region_code"] not in region_codes for m in markets):
        raise ValueError("상권 자료에 행정동 중심 자료와 연결되지 않는 코드가 있습니다.")
    payload = {
        "metadata": {
            "collected_on": datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(),
            "provider": "서울신용보증재단 · 서울시 상권분석서비스",
            "source_crs": "EPSG:5181", "region_count": len(regions), "market_count": len(markets),
            "reference_date": "원본 CSV에 별도 좌표 기준일이 제공되지 않습니다.",
            "sources": {
                kind: {
                    "url": f"https://data.seoul.go.kr/dataList/{dataset}/S/1/datasetView.do",
                    "original_sha256": hashlib.sha256(originals[kind][0]).hexdigest(),
                } for kind, dataset in DATASETS.items()
            },
        },
        "regions": sorted(regions, key=lambda r: r["code"]),
        "markets": sorted(markets, key=lambda r: r["code"]),
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"행정동 {len(regions)}곳과 상권 {len(markets)}곳의 공식 위치 자료를 저장했습니다.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path)
    prepare(parser.parse_args().source_dir)
