"""讀取 list.txt 與 schools.json 的學校名錄載入器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from .models import School

DEFAULT_LIST_TXT = Path("/home/antigravity/list.txt")
DEFAULT_SCHOOLS_JSON = Path(__file__).resolve().parent.parent / "data" / "schools.json"


def load_schools_from_list_txt(path: Path = DEFAULT_LIST_TXT) -> List[School]:
    schools: List[School] = []
    with path.open("r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 6:
                continue
            code, name, ownership, levels_raw, city, url = parts[:6]
            levels = [x.strip() for x in levels_raw.split("/") if x.strip()]
            schools.append(
                School(
                    code=code.strip(),
                    name=name.strip(),
                    ownership=ownership.strip(),
                    levels=levels,
                    city=city.strip(),
                    url=url.strip(),
                )
            )
    return schools


def load_schools(
    list_txt: Optional[Path] = None,
    schools_json: Optional[Path] = None,
) -> List[School]:
    json_path = schools_json or DEFAULT_SCHOOLS_JSON
    txt_path = list_txt or DEFAULT_LIST_TXT
    if list_txt is not None and txt_path.exists():
        return load_schools_from_list_txt(txt_path)
    if json_path.exists():
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        return [
            School(
                code=item["code"],
                name=item["name"],
                ownership=item["ownership"],
                levels=item["levels"],
                city=item["city"],
                url=item["url"],
                alt_urls=item.get("alt_urls", []),
                address=item.get("address", ""),
                phone=item.get("phone", ""),
            )
            for item in raw
        ]
    return load_schools_from_list_txt(txt_path)


def filter_schools(
    schools: List[School],
    levels: Optional[List[str]] = None,
    cities: Optional[List[str]] = None,
    ownership: str = "全部",
    name_query: str = "",
) -> List[School]:
    out: List[School] = []
    nq = name_query.strip()
    for s in schools:
        if levels and not s.matches_levels(levels):
            continue
        if cities and not s.matches_city(cities):
            continue
        if not s.matches_ownership(ownership):
            continue
        if nq and nq not in s.name and nq not in s.code:
            continue
        out.append(s)
    return out


def prioritize_schools(
    schools: List[School],
    tracker_sites: Optional[dict] = None,
) -> List[School]:
    """
    智慧校網排序演算法（擴大覆蓋率與收集速度）：
    1. 已知高產出且健康站點（上次有抓到教甄公告、無連續失敗）優先
    2. 尚未掃描過之學校，依縣市輪詢交錯（Round-Robin），避免小額上限只集中在單一縣市
    3. 先前掃過但暫無公告之健康站點（亦跨縣市輪詢）
    4. 連續失效／逾時站點排在最後，避免拖慢整體進度
    """
    from collections import deque

    sites = tracker_sites or {}
    t_hot: List[School] = []
    t_new: List[School] = []
    t_cool: List[School] = []
    t_err: List[tuple[int, School]] = []

    for s in schools:
        st = sites.get(s.code)
        if not isinstance(st, dict):
            t_new.append(s)
            continue
        errs = int(st.get("consecutive_errors") or 0)
        if errs >= 2:
            t_err.append((errs, s))
            continue
        if int(st.get("last_ann_count") or 0) > 0:
            t_hot.append(s)
        else:
            t_cool.append(s)

    def _interleave_by_city(items: List[School]) -> List[School]:
        if len(items) <= 1:
            return items
        buckets: dict[str, deque[School]] = {}
        for item in items:
            buckets.setdefault(item.city or "其他", deque()).append(item)
        out: List[School] = []
        while buckets:
            empty = []
            for c, q in buckets.items():
                if q:
                    out.append(q.popleft())
                if not q:
                    empty.append(c)
            for c in empty:
                del buckets[c]
        return out

    t_err.sort(key=lambda x: x[0])
    return _interleave_by_city(t_hot) + _interleave_by_city(t_new) + _interleave_by_city(t_cool) + [s for _, s in t_err]

