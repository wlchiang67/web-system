# -*- coding: utf-8 -*-
"""igogosport 商品饋給轉換器（Google Merchant XML ＋ ChatGPT Ads CSV，同一次產出）。
來源：Shopline 內建饋給 XML（每店一份、不可設定）。
做的事：每支商品加 custom_label_0（形態）、custom_label_1（福利品）、修 brand；其餘欄位原封不動。
輸出：
  feeds/igogosport_google.xml  Google Merchant Center 用（GitHub Pages 服務）
  feeds/igogosport.csv         ChatGPT Ads Manager 用（OpenAI product feed 規格，由同一批改寫後的商品轉出）
  feeds/feed_report.json       分布統計（給日報盯）；csv 區塊是 CSV 的統計與驗證結果
規則順序＝優先權，第一條命中就停。標題優先、product_type 備援。
CSV 任何一關沒過（筆數掉 30% 以上、必填大量缺漏、格式驗證失敗）就保留上一份，不覆蓋；XML 照常更新。"""
import re, os, io, csv, sys, json, html, datetime, decimal, collections, pathlib, urllib.request

SRC = "https://shopline-feeds.s3.amazonaws.com/majority/eric483.xml"
HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "igogosport_google.xml"
REPORT = HERE / "feed_report.json"
CSV_OUT = HERE / "igogosport.csv"

# ── ChatGPT Ads CSV（規格：developers.openai.com/commerce/specs/file-upload/products）──
SELLER_NAME = "igogosport"
SELLER_URL = "https://store.igogosport.com"
TARGET_COUNTRIES = "TW"
CURRENCY = "TWD"
CSV_FIELDS = ["item_id", "title", "description", "url", "image_url", "brand", "seller_name", "seller_url",
              "price", "sale_price", "availability", "condition", "group_id", "listing_has_variations", "variant_dict",
              "color", "size", "product_category", "target_countries", "is_ads_eligible", "ads_metadata"]
CSV_REQUIRED = ["item_id", "title", "description", "url", "image_url", "brand", "seller_name", "price",
                "availability", "target_countries", "is_ads_eligible"]
AVAIL_MAP = {"in stock": "in_stock", "in_stock": "in_stock", "out of stock": "out_of_stock", "out_of_stock": "out_of_stock",
             "preorder": "pre_order", "pre_order": "pre_order", "backorder": "backorder"}
CONDITIONS = {"new", "refurbished", "used"}
NOT_NEW_RE = re.compile(r"福利品|盒損品|二手品|整新品|展示品|維修品|非賣品")   # 標題有這些字 → 不投廣告
MAX_DROP = 0.30          # 筆數比上一份正常版本少超過 30% → 不覆蓋（手動執行可用 allow_drop 放行）
MAX_EXCLUDED = 0.20      # 被排除（必填缺漏等）超過 20% → 視為資料異常，不覆蓋
TPE = datetime.timezone(datetime.timedelta(hours=8))

# (標籤, 標題 regex, product_type 關鍵字) —— 由上往下
FORM_RULES = [
    ("kids_cam",       r"兒童相機|拍立得|Insta ?Wi|Insta 系列|熱感",              ["兒童相機"]),
    ("kids_watch",     r"兒童手錶|\bFone\b",                                  ["myFirst｜兒童手錶", "兒童專區>兒童手錶"]),  # 不能只寫「兒童手錶」，myFirst 父層路徑也含這四個字
    ("kids_hp",        r"兒童.{0,6}(耳機|耳罩|頭戴)|兒童耳機",                    ["兒童耳機"]),   # 2026-10-27：EM01「兒童降噪耳罩」原本落到 overear
    ("3dpen",          r"3D ?列印筆|3D Pen",                                  ["3D列印筆"]),
    ("cardo_acc",      r"Cardo .*(基座|配件|套裝|喇叭升級|麥克風套件|電池)",         ["Cardo｜配件", "套裝配件"]),
    # 生活小物先擋掉：ADAMOUTDOOR 風扇會撞 OUTDOOR、頸掛式風扇會撞頸掛
    ("accessory",      r"風扇|按摩|鬧鐘|保溫瓶|製冷|暖手",                        []),
    ("cardo_bike",     r"Cardo.*(SYNC|自行車|單車|腳踏車)",                      ["自行車藍牙耳機"]),   # 2026-10 新品 SYNC
    ("cardo_outdoor",  r"Cardo.*(OUTDOOR|戶外)|PACKTALK OUTDOOR",              ["戶外運動藍牙耳機"]),
    ("cardo_moto",     r"安全帽",                                              ["安全帽藍牙耳機", "車用耳機"]),
    # 發射器先於耳機規則：Cleer ARC II/3 藍牙發射器 會撞 ARC
    ("transmitter",    r"發射|接收器|Transmitter",                              ["藍牙發射"]),
    # 支架/壁掛先於喇叭：Audio Pro 喇叭支架不是喇叭（保護殼類排除，交給 case）
    ("accessory",      r"^(?!.*保護殼).*(支架|壁掛|底座|立架|腳架)",              []),
    # 喇叭先於耳機規則：JBuds Party／JBL Clip 4 等喇叭標題會撞 Buds／Clip
    ("turntable",      r"^(?!.*內建.*喇叭).*(唱盤|黑膠)",                      []),   # Eric 10/12：純唱盤不進喇叭；內建藍牙喇叭的唱盤算喇叭
    ("soundbar",       r"Soundbar|聲霸",                                       ["SoundBar"]),
    ("speaker",        r"喇叭|Speaker|音響|收音機",                           ["藍牙喇叭", "WiFi 喇叭"]),
    ("camera",         r"Looki|生活相機|穿戴式相機",                            ["AI 生活相機"]),   # Looki L1 Go Clip 隨身夾會撞 Clip
    ("hearing",        r"輔聽",                                                ["輔聽器"]),   # 先於骨傳導：Kaibo Hear Pro 是輔聽器
    ("bone",           r"骨傳導",                                              ["骨傳導耳機"]),
    ("open",           r"開放式|耳夾|\bClip\b|JLab FLEX|\bARC\b|Open Jump|OPEN SPORT", ["開放式耳機"]),
    ("overear",        r"耳罩|頭戴|監聽|Headphone|Lux ANC|Wave Pro|Major\b|Studio|Monitor \d|M20x|S220", ["耳罩式"]),
    ("neckband",       r"頸掛",                                                ["頸掛式耳機"]),
    ("wired",          r"有線耳機|耳道式|線控",                                  ["有線耳機"]),
    ("webcam",         r"攝影機|視訊會議|會議系統|PANA|Desk Mate",                 ["網路攝影機", "視訊會議", "會議系統"]),
    ("mic",            r"麥克風",                                              ["辦公專區>麥克風"]),
    ("cricut_machine", r"裁切機|燙印機|EasyPress|Cricut (Joy|Maker|Explore|Venture)\b", ["裁切機/燙印機"]),
    ("cricut_acc",     r"Cricut",                                              ["Cricut｜"]),
    ("marker",         r"麥克筆|素描本|Ohuhu",                                   ["麥克筆", "繪畫用具"]),
    ("guitar",         r"吉他",                                                ["無弦吉他"]),
    ("case",           r"手機殼|保護殼|殼$|FlexFolio|EvoShe|MagSafe",            ["手機殼", "保護殼"]),
    # tws 放在耳罩/有線/攝影機/輔聽/保護殼之後：JLab 什麼都叫 JBuds，只能認「真無線」
    ("tws",            r"真無線|\bTWS\b",                                      ["真無線藍牙耳機"]),
    ("travel",         r"Skross|萬國|轉接頭|行李|旅行",                           ["萬國插", "旅遊專區"]),
    ("charger",        r"充電|行動電源|快充",                                    ["充電專區"]),
    ("cleaner",        r"WHOOSH|清潔",                                         ["螢幕清潔"]),
    ("hearing",        r"輔聽",                                                ["輔聽器"]),
    ("watchband",      r"錶帶|Apple watch",                                    ["Apple Watch錶帶"]),
    ("hrm",            r"心跳帶",                                              ["心跳帶"]),
    ("accessory",      r"配件|支架|吊飾|磁鐵|頸枕|按摩|鬧鐘|保溫瓶|風扇|相框",           ["周邊配件", "配件"]),
]
OUTLET_RE = re.compile(r"福利品|盒損品|展示品|爆品")
BRANDS = ["JLab", "EarFun", "Earfun", "Cleer", "myFirst", "Cardo", "iClever", "Tribit", "Audio Pro", "Cricut", "Ohuhu",
          "OXS", "Skross", "瑞士Skross", "Puro", "Creative", "Kaibo", "Marley", "Enya", "Coolpo", "Philips", "PHILIPS",
          "OneOdio", "Marshall", "BUTTONS", "DECODED", "Decoded", "Tech21", "WHOOSH", "Whoosh", "Motorola", "Nuheara",
          "Urbanista", "BeHear", "JBL", "UE", "Harman Kardon", "Blue", "1Mii", "Looki", "DOSHISHA", "LEXON", "Scosche",
          "Kreafunk", "ANFAST", "JAM", "Ampere", "Lexin", "ENACFIRE", "LinearFlux", "WhalesBot", "Garmin", "Apple",
          "Steve Madden", "Nine West", "鐵三角", "Audio-Technica", "ATH"]
BRAND_CANON = {"earfun": "EarFun", "瑞士skross": "Skross", "philips": "Philips", "decoded": "Decoded", "whoosh": "Whoosh",
               "鐵三角": "Audio-Technica", "ath": "Audio-Technica", "ue": "Ultimate Ears"}

def strip_tags(s): return re.sub(r"[💰⭐✨🔥🎮]", "", html.unescape(s))

def label0(title, ptype):
    for lab, trx, pkeys in FORM_RULES:
        if re.search(trx, title, re.I): return lab, "title"
    for lab, trx, pkeys in FORM_RULES:
        if any(k in ptype for k in pkeys): return lab, "ptype"
    return "", ""

def brand_of(title, ptype):
    m = re.search(r"(?:找品牌|更多品牌)\s*>\s*([^｜>|]+)｜", ptype)
    if m:
        b = m.group(1).strip(); return BRAND_CANON.get(b.lower(), b)
    t = re.sub(r"^【[^】]*】\s*", "", title)
    for b in sorted(BRANDS, key=len, reverse=True):
        if re.match(re.escape(b) + r"(\b|[^A-Za-z])", t, re.I): return BRAND_CANON.get(b.lower(), b)
    return ""


# ════════ ChatGPT Ads CSV ════════
def _g(item, tag):
    m = re.search(rf"<g:{tag}>(.*?)</g:{tag}>", item, re.S)
    return re.sub(r"\s+", " ", html.unescape(m.group(1))).strip() if m else ""

def _money(text):
    """'4280 TWD' → Decimal；幣別不是 TWD 或格式不對 → None。"""
    m = re.fullmatch(r"(\d+(?:\.\d{1,2})?)\s*([A-Za-z]{3})", text or "")
    if not m or m.group(2).upper() != CURRENCY: return None
    return decimal.Decimal(m.group(1))

def _fmt_money(d):
    d = d.quantize(decimal.Decimal("0.01"))
    return (f"{d:.0f}" if d == d.to_integral_value() else f"{d:.2f}") + " " + CURRENCY

def _sale_active(window, now):
    """Shopline 的特價期間 'start/end'。沒寫期間＝一直有效；寫了但現在不在期間內（或看不懂）＝無效。"""
    if not window: return True
    try:
        a, b = [datetime.datetime.strptime(x.strip(), "%Y-%m-%dT%H:%M%z") for x in window.split("/")]
        return a <= now <= b
    except Exception:
        return False

def _is_https(u): return bool(re.fullmatch(r"https://[^\s/]+/\S+", u or ""))

def build_csv_rows(entries, now):
    """entries: [(改寫後的 <item> XML, 判定品牌, label0, label1)]。回傳 (rows, excluded, ineligible_reasons)。"""
    recs = []
    for item, br, l0, l1 in entries:
        r = {k: _g(item, t) for k, t in [("id", "id"), ("title", "title"), ("description", "description"), ("link", "link"),
             ("image", "image_link"), ("ptype", "product_type"), ("condition", "condition"), ("avail", "availability"),
             ("price", "price"), ("sale", "sale_price"), ("sale_window", "sale_price_effective_date"),
             ("group", "item_group_id"), ("color", "color"), ("size", "size")]}
        r.update(brand=br, l0=l0, l1=l1)
        recs.append(r)
    group_n = collections.Counter(r["group"] for r in recs if r["group"])
    group_titles = collections.defaultdict(set)
    for r in recs: group_titles[r["group"]].add(r["title"])

    rows, excluded, seen = [], [], set()
    why_not = collections.Counter()
    for r in recs:
        price = _money(r["price"]); avail = AVAIL_MAP.get(r["avail"].lower())
        miss = [f for f, ok in [("item_id", r["id"]), ("title", r["title"]), ("description", r["description"]),
                                ("url", r["link"]), ("image_url", r["image"]), ("brand", r["brand"]),
                                ("price", price is not None and price > 0), ("availability", avail)] if not ok]
        reason = ""
        if miss: reason = "缺必填或格式不符：" + "、".join(miss)
        elif not re.match(r"https?://", r["link"]) or not re.match(r"https?://", r["image"]): reason = "網址格式不符"
        elif r["id"] in seen: reason = "item_id 重複"
        if reason:
            excluded.append({"item_id": r["id"], "title": r["title"], "reason": reason, "missing": miss}); continue
        seen.add(r["id"])

        sale = _money(r["sale"])
        if sale is not None and 0 < sale < price and not _sale_active(r["sale_window"], now):
            why_not["_sale_out_of_window"] += 1      # 限時價（夜殺等）不在期間內：Shopline 饋給沒給平日特價，只能留空
        if not (sale is not None and 0 < sale < price and _sale_active(r["sale_window"], now)): sale = None
        effective = sale if sale is not None else price

        multi = bool(r["group"]) and r["group"] != r["id"] and group_n[r["group"]] > 1
        title = r["title"]
        if multi and len(group_titles[r["group"]]) == 1:      # 同商品各規格標題一樣 → 補上實際顏色／尺寸（標題已有就不重複）
            extra = [v for v in (r["color"], r["size"]) if v and v.lower() not in title.lower()]
            if extra: title = f"{title} - {' / '.join(extra)}"
        vdict = {k: v for k, v in (("color", r["color"]), ("size", r["size"])) if v} if multi else {}
        cond = r["condition"] if r["condition"] in CONDITIONS else ""

        fails = []
        if cond != "new": fails.append("非全新品")
        if avail != "in_stock": fails.append("無庫存")
        if r["l1"] == "outlet": fails.append("福利品(outlet)")
        if NOT_NEW_RE.search(r["title"]): fails.append("標題含福利品等字樣")
        if not (effective > 0): fails.append("售價不大於0")
        if not (_is_https(r["link"]) and _is_https(r["image"])): fails.append("網址不是 https")
        for f in fails: why_not[f] += 1
        meta = {k: v for k, v in (("custom_label_0", r["l0"]), ("custom_label_1", r["l1"])) if v}
        rows.append({
            "item_id": r["id"], "title": title, "description": r["description"], "url": r["link"], "image_url": r["image"],
            "brand": r["brand"], "seller_name": SELLER_NAME, "seller_url": SELLER_URL,
            "price": _fmt_money(price), "sale_price": _fmt_money(sale) if sale is not None else "",
            "availability": avail, "condition": cond,
            "group_id": r["group"] if r["group"] and r["group"] != r["id"] else "",
            "listing_has_variations": "true" if multi else "",
            "variant_dict": json.dumps(vdict, ensure_ascii=False, separators=(",", ":")) if vdict else "",
            "color": r["color"], "size": r["size"], "product_category": r["ptype"],
            "target_countries": TARGET_COUNTRIES, "is_ads_eligible": "false" if fails else "true",
            "ads_metadata": json.dumps(meta, ensure_ascii=False, separators=(",", ":")) if meta else "",
        })
    return rows, excluded, why_not

def csv_bytes(rows):
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writeheader(); w.writerows(rows)
    return buf.getvalue().encode("utf-8")      # UTF-8、無 BOM

def validate_csv(data, expected_rows):
    """把剛產出的 CSV 位元組重新解析一次，回傳錯誤清單（空＝通過）。"""
    errs = []
    if data.startswith(b"\xef\xbb\xbf"): errs.append("有 BOM")
    try: text = data.decode("utf-8")
    except UnicodeDecodeError as e: return [f"不是合法 UTF-8：{e}"]
    if "\ufffd" in text: errs.append("含亂碼替代字元")
    rd = list(csv.reader(io.StringIO(text, newline="")))
    if not rd or rd[0] != CSV_FIELDS: return errs + ["欄位名稱列不符"]
    body = rd[1:]
    if len(body) != expected_rows: errs.append(f"筆數不符：寫 {expected_rows}、讀回 {len(body)}")
    ids = set(); money = re.compile(rf"\d+(\.\d{{2}})? {CURRENCY}")
    def bad(i, msg):
        if len(errs) < 20: errs.append(f"第 {i} 列 {msg}")
    for i, cells in enumerate(body, start=2):
        if len(cells) != len(CSV_FIELDS): bad(i, f"欄數 {len(cells)}"); continue
        r = dict(zip(CSV_FIELDS, cells))
        for f in CSV_REQUIRED:
            if not r[f].strip(): bad(i, f"必填 {f} 空白")
        if r["item_id"] in ids: bad(i, f"item_id 重複 {r['item_id']}")
        ids.add(r["item_id"])
        price_ok = bool(money.fullmatch(r["price"]))
        if not price_ok: bad(i, f"price 格式 {r['price']!r}")
        elif not decimal.Decimal(r["price"].split()[0]) > 0: bad(i, "price 不大於 0")
        if r["sale_price"]:
            if not money.fullmatch(r["sale_price"]): bad(i, f"sale_price 格式 {r['sale_price']!r}")
            elif price_ok and not (0 < decimal.Decimal(r["sale_price"].split()[0]) < decimal.Decimal(r["price"].split()[0])): bad(i, "sale_price 沒有低於 price")
        if r["availability"] not in set(AVAIL_MAP.values()): bad(i, f"availability {r['availability']!r}")
        if r["condition"] and r["condition"] not in CONDITIONS: bad(i, f"condition {r['condition']!r}")
        if r["is_ads_eligible"] not in ("true", "false"): bad(i, f"is_ads_eligible {r['is_ads_eligible']!r}")
        if r["listing_has_variations"] not in ("", "true", "false"): bad(i, "listing_has_variations 不是布林")
        if r["target_countries"] != TARGET_COUNTRIES: bad(i, "target_countries 不符")
        for f in ("url", "image_url"):
            if not re.fullmatch(r"https?://[^\s/]+/\S+", r[f]): bad(i, f"{f} 格式 {r[f][:60]!r}")
        if r["group_id"] and r["group_id"] == r["item_id"]: bad(i, "group_id 與 item_id 相同")
        for f in ("variant_dict", "ads_metadata"):
            if r[f]:
                try:
                    o = json.loads(r[f]); assert isinstance(o, dict) and all(isinstance(v, str) for v in o.values())
                except Exception: bad(i, f"{f} 不是字串值的 JSON 物件")
        if r["is_ads_eligible"] == "true" and (NOT_NEW_RE.search(r["title"]) or '"custom_label_1":"outlet"' in r["ads_metadata"]
                                               or r["condition"] != "new" or r["availability"] != "in_stock"):
            bad(i, "不該投放的商品被標成可投放")
    return errs

def build_csv(entries, total_items, prev_csv, now):
    """產出 CSV 並回傳 report 的 csv 區塊。任何一關沒過就丟 RuntimeError，由呼叫端保留上一份。"""
    rows, excluded, why_not = build_csv_rows(entries, now)
    if not rows: raise RuntimeError("CSV 可輸出商品為 0")
    if len(excluded) > total_items * MAX_EXCLUDED:
        raise RuntimeError(f"必填欄位大量異常：{len(excluded)}/{total_items} 支被排除")
    allow_drop = os.environ.get("FEED_ALLOW_DROP", "").strip().lower() in ("1", "true", "yes")
    for key, cur in (("total_items", total_items), ("csv_exported_items", len(rows))):
        prev = (prev_csv or {}).get(key)
        if isinstance(prev, int) and prev > 0 and cur < prev * (1 - MAX_DROP) and not allow_drop:
            raise RuntimeError(f"{key} 從 {prev} 掉到 {cur}（超過 {int(MAX_DROP * 100)}%）；確認無誤請手動執行並勾 allow_drop")
    data = csv_bytes(rows)
    errs = validate_csv(data, len(rows))
    if errs: raise RuntimeError("CSV 格式驗證失敗：" + "；".join(errs[:8]))
    tmp = CSV_OUT.with_suffix(".csv.tmp")
    tmp.write_bytes(data); os.replace(tmp, CSV_OUT)        # 驗過才換上去

    ok = [r for r in rows if r["is_ads_eligible"] == "true"]
    def by(rs, f): return dict(sorted(collections.Counter(f(r) for r in rs).items(), key=lambda kv: -kv[1]))
    label0 = lambda r: (json.loads(r["ads_metadata"]) if r["ads_metadata"] else {}).get("custom_label_0", "(none)")
    missing = collections.Counter(f for e in excluded for f in e["missing"])
    sale_cleared = why_not.pop("_sale_out_of_window", 0)
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "total_items": total_items,
        "csv_exported_items": len(rows),
        "ads_eligible_items": len(ok),
        "ads_ineligible_items": len(rows) - len(ok),
        "excluded_items": len(excluded),
        "duplicate_ids": sum(1 for e in excluded if e["reason"] == "item_id 重複"),
        "missing_required_fields": dict(missing),
        "out_of_stock_items": sum(1 for r in rows if r["availability"] == "out_of_stock"),
        "outlet_items": sum(1 for r in rows if '"custom_label_1":"outlet"' in r["ads_metadata"]),
        "eligible_by_brand": by(ok, lambda r: r["brand"]),
        "eligible_by_category": by(ok, label0),
        "ineligible_reasons": dict(why_not),
        "with_sale_price": sum(1 for r in rows if r["sale_price"]),
        "sale_price_cleared_out_of_window": sale_cleared,
        "excluded": [{k: e[k] for k in ("item_id", "title", "reason")} for e in excluded],
        "csv_file_size": len(data),
        "validation_status": "ok",
    }

def main():
    raw = urllib.request.urlopen(SRC, timeout=120).read().decode("utf-8")
    items = re.findall(r"<item>.*?</item>", raw, flags=re.S)
    if len(items) < 500: sys.exit(f"ABORT: only {len(items)} items — source looks broken, keep previous feed")
    stats = {"label0": {}, "label1": {}, "brand": {}, "label0_source": {}, "unlabeled_instock": []}
    try: prev_csv = json.loads(REPORT.read_text(encoding="utf-8")).get("csv")
    except Exception: prev_csv = None
    entries = []      # 改寫後的商品，XML 與 CSV 共用這一份
    def rewrite(item):
        title = strip_tags(re.search(r"<g:title>(.*?)</g:title>", item, re.S).group(1))
        pt_m = re.search(r"<g:product_type>(.*?)</g:product_type>", item, re.S)
        ptype = strip_tags(pt_m.group(1)) if pt_m else ""
        avail = re.search(r"<g:availability>(.*?)</g:availability>", item).group(1)
        l0, src = label0(title, ptype)
        l1 = "outlet" if (OUTLET_RE.search(title) or "福利品" in ptype or "盒損品" in ptype) else ""
        br = brand_of(title, ptype)
        stats["label0"][l0 or "(none)"] = stats["label0"].get(l0 or "(none)", 0) + 1
        stats["label1"][l1 or "(none)"] = stats["label1"].get(l1 or "(none)", 0) + 1
        stats["brand"][br or "(none)"] = stats["brand"].get(br or "(none)", 0) + 1
        stats["label0_source"][src or "(none)"] = stats["label0_source"].get(src or "(none)", 0) + 1
        if not l0 and avail == "in stock" and not l1: stats["unlabeled_instock"].append(title)
        add = f"<g:custom_label_0>{html.escape(l0)}</g:custom_label_0><g:custom_label_1>{html.escape(l1)}</g:custom_label_1>"
        item = re.sub(r"</item>\s*$", add + "</item>", item)
        if br: item = re.sub(r"<g:brand>.*?</g:brand>", f"<g:brand>{html.escape(br)}</g:brand>", item, count=1, flags=re.S)
        entries.append((item, br, l0, l1))
        return item
    pos = 0; out = []
    for m in re.finditer(r"<item>.*?</item>", raw, flags=re.S):
        out.append(raw[pos:m.start()]); out.append(rewrite(m.group(0))); pos = m.end()
    out.append(raw[pos:])
    OUT.write_text("".join(out), encoding="utf-8")
    now = datetime.datetime.now(TPE)
    stats["generated_at"] = now.isoformat(timespec="seconds")
    stats["items"] = len(items)
    try:
        stats["csv"] = build_csv(entries, len(items), prev_csv, now)
        c = stats["csv"]
        print(f"csv ok | 輸出 {c['csv_exported_items']} | 可投放 {c['ads_eligible_items']} | 排除 {c['excluded_items']} | {c['csv_file_size']} bytes")
    except Exception as e:      # CSV 出問題不拖累 XML：保留上一份 CSV 與上一份正常統計，只記錯誤
        stats["csv"] = dict(prev_csv or {}, validation_status="failed", error=str(e), failed_at=now.isoformat(timespec="seconds"))
        print(f"::error title=ChatGPT CSV 未更新::{e}")
    REPORT.write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"items {len(items)} | label0 {dict(sorted(stats['label0'].items(), key=lambda kv: -kv[1]))}")
    print(f"label0 source {stats['label0_source']} | outlet {stats['label1']}")
    print(f"brand (none) = {stats['brand'].get('(none)', 0)} | unlabeled in-stock = {len(stats['unlabeled_instock'])}")
    for t in stats["unlabeled_instock"][:30]: print("   ", t)

if __name__ == "__main__":
    main()
