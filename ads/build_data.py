# -*- coding: utf-8 -*-
"""廣告投放監測儀表板：把各平台原始回傳合併成 data/ads.json。

用法：python build_data.py [原始資料夾]
  原始資料夾預設 C:\\claude\\agent\\11-廣告投放監測\\dashboard_raw
  蝦皮另外讀 C:\\claude\\agent\\11-廣告投放監測\\scripts\\out\\shopee_ads_*.json

原始檔命名（檔名開頭決定平台，後面隨意，通常帶日期區間）：
  google_*.json  Google Ads GAQL 回傳（campaign × segments.date）
  meta_*.json    Pipeboard bulk_get_insights（level=campaign, time_breakdown=day, compact）
  tiktok_*.json  TikTok integrated report（AUCTION_CAMPAIGN, campaign_id + stat_time_day）

做法：先載入既有的 data/ads.json，再用原始檔覆蓋同一天同一活動的數字。
所以每次更新只要拉最近 35 天（涵蓋轉換回填），舊資料會留著。
這支程式只讀檔、寫 data/ads.json，不連任何廣告帳戶。
"""
import os, re, sys, io, json, glob, datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "ads.json")
RAW = sys.argv[1] if len(sys.argv) > 1 else r"C:\claude\agent\11-廣告投放監測\dashboard_raw"
SHOPEE_DIR = r"C:\claude\agent\11-廣告投放監測\scripts\out"
USD_TWD = 31.5          # TikTok 帳戶以美元計價；沿用 2026-08-28 基線文件的換算
ACCOUNT_BE = 2.9        # 官網全品牌混合損益兩平
SHOPEE_BE = 5.2         # 蝦皮（含平台費用）損益兩平

# 平台：順序固定，顏色跟著平台走（頁面依這個順序配色）
PLATFORMS = [
    {"key": "google", "name": "Google Ads", "state": "ok"},
    {"key": "meta", "name": "Meta（FB／IG）", "state": "ok"},
    {"key": "shopee", "name": "蝦皮廣告", "state": "ok"},
    {"key": "tiktok", "name": "TikTok", "state": "ok"},
    {"key": "chatgpt", "name": "ChatGPT Ads", "state": "pending",
     "note": "商品目錄已上線；成效資料還沒有來源，接上後才會有數字"},
    {"key": "line", "name": "LINE 廣告", "state": "none"},
]

# 品牌損益兩平（出處：11-廣告投放監測/品牌break-even基準表.md，官網通路）
BRAND_BE = {
    "Cardo": 2.9, "JLab": 3.0, "EarFun": 2.2, "myFirst": 2.9, "Cleer": 5.8,
    "Audio Pro": 2.7, "iClever": 1.9, "OXS": 2.6, "Marshall": 3.9, "Puro": 2.8,
    "Cricut": 3.6, "Ohuhu": 2.6, "Tribit": 4.6, "SKROSS": 4.1, "Coolpo": 7.3,
}
# 活動名稱 → 品牌（由上往下，第一個符合的算數；都不符合＝多品牌）
BRAND_RULES = [
    (r"cardo", "Cardo"), (r"myfirst|兒童手錶", "myFirst"), (r"jlab", "JLab"),
    (r"earfun", "EarFun"), (r"enya|無弦吉他", "Enya"), (r"cleer", "Cleer"),
    (r"iclever", "iClever"), (r"looki", "Looki"), (r"ohuhu|麥克筆", "Ohuhu"),
    (r"skross", "SKROSS"), (r"audio ?pro", "Audio Pro"), (r"cricut|裁切機", "Cricut"),
    (r"whoosh", "Whoosh"),
]
MULTI = "多品牌"


def brand_of(name):
    low = name.lower()
    for pat, b in BRAND_RULES:
        if re.search(pat, low):
            return b
    return MULTI


def be_of(platform, brand, shop=None):
    """回傳 (損益兩平, 是否為估計值)。"""
    if platform == "shopee":
        return (BRAND_BE["Cricut"], False) if shop == "cricut" else (SHOPEE_BE, False)
    if brand in BRAND_BE:
        return BRAND_BE[brand], False
    return ACCOUNT_BE, brand != MULTI   # 沒有品牌基準的先用帳戶整體 2.9，標成估計


def short_name(platform, name):
    s = name
    if platform == "google":
        s = re.sub(r"^C1-點擊-", "搜尋-", s)
        s = re.sub(r"-?\s*(目標)?\\轉換\\網站瀏覽$", "", s)
        s = re.sub(r"-$", "", s)
    return s.strip()


camps = {}   # (platform, id) -> meta
rows = {}    # (date, platform, id) -> [spend, impr, clicks, conv, value]

# ---------- 既有資料 ----------
old = {}
if os.path.exists(OUT):
    old = json.load(open(OUT, encoding="utf-8"))
    oc = old.get("campaigns", [])
    for c in oc:
        camps[(c["p"], c["id"])] = dict(c)
    for d, ci, sp, im, ck, cv, val in old.get("rows", []):
        c = oc[ci]
        rows[(d, c["p"], c["id"])] = [sp, im, ck, cv, val]
    print("既有資料：", len(rows), "列")


def put(platform, cid, name, date, spend, impr, clicks, conv, value, **extra):
    k = (platform, str(cid))
    c = camps.setdefault(k, {"p": platform, "id": str(cid)})
    c["raw"] = name
    c.update(extra)
    rows[(date, platform, str(cid))] = [round(spend, 2), int(impr), int(clicks), round(conv, 2), round(value, 2)]


def files(prefix):
    return sorted(glob.glob(os.path.join(RAW, prefix + "_*.json")), key=os.path.getmtime)


# ---------- Google ----------
for fn in files("google"):
    j = json.load(open(fn, encoding="utf-8"))
    for r in j.get("results", []):
        c, m = r["campaign"], r["metrics"]
        ctype = {"PERFORMANCE_MAX": "PMax", "SEARCH": "搜尋"}.get(c.get("advertisingChannelType"), c.get("advertisingChannelType", ""))
        put("google", c["id"], c["name"], r["segments"]["date"],
            int(m.get("costMicros", 0)) / 1e6, m.get("impressions", 0), m.get("clicks", 0),
            float(m.get("conversions", 0)), float(m.get("conversionsValue", 0)),
            type=ctype, status="投放中" if c.get("status") == "ENABLED" else "已暫停", goal="conv")
    print("google", os.path.basename(fn), j.get("total_results"))

# ---------- Meta ----------
for fn in files("meta"):
    j = json.load(open(fn, encoding="utf-8"))
    n = 0
    for acct in j.get("results", []):
        for c in acct.get("campaigns", []):
            name = c["campaign_name"]
            goal = "traffic" if re.search(r"流量|曝光", name) else "conv"
            st = "投放中" if c.get("effective_status") == "ACTIVE" else "已暫停"
            sp = c.get("spend_by_period") or {}
            im = c.get("impressions_by_period") or {}
            ck = c.get("clicks_by_period") or {}
            cv = c.get("purchase_conversions_by_period") or {}
            vl = c.get("purchase_conversion_value_by_period") or {}
            for d in sorted(set(sp) | set(im)):
                if not (sp.get(d) or im.get(d)):
                    continue
                put("meta", c["campaign_id"], name, d, float(sp.get(d) or 0), im.get(d) or 0,
                    ck.get(d) or 0, float(cv.get(d) or 0), float(vl.get(d) or 0),
                    type="轉換" if goal == "conv" else "流量／曝光", status=st, goal=goal)
                n += 1
    print("meta", os.path.basename(fn), n)

# ---------- TikTok（美元 → 台幣）----------
TIKTOK_NAMES = {"1846650953201793": "轉換廣告"}
for fn in files("tiktok"):
    j = json.load(open(fn, encoding="utf-8"))
    for r in j.get("rows", []):
        d, m = r["dimensions"], r["metrics"]
        cid = d["campaign_id"]
        put("tiktok", cid, TIKTOK_NAMES.get(cid, "活動 " + cid), d["stat_time_day"][:10],
            float(m.get("spend", 0)) * USD_TWD, m.get("impressions", 0), m.get("clicks", 0),
            float(m.get("complete_payment", 0)), float(m.get("total_complete_payment_rate", 0)) * USD_TWD,
            type="轉換", status="投放中", goal="conv")
    print("tiktok", os.path.basename(fn), len(j.get("rows", [])))

# ---------- 蝦皮（店層級每日；broad 口徑＝點廣告後 7 天內買店內任何商品）----------
SHOP_BRAND = {"tw": MULTI, "jlab": "JLab", "cricut": "Cricut"}
for fn in sorted(glob.glob(os.path.join(SHOPEE_DIR, "shopee_ads_20*.json")), key=os.path.getmtime):
    try:
        j = json.load(open(fn, encoding="utf-8"))
    except Exception:
        continue
    for shop, v in (j.get("shops") or {}).items():
        dl = v.get("daily")
        if not isinstance(dl, list):
            continue
        for x in dl:
            dd, mm, yy = x["date"].split("-")
            if not (x.get("expense") or x.get("impression")):
                continue
            put("shopee", shop, v.get("name") or shop, f"{yy}-{mm}-{dd}",
                float(x.get("expense") or 0), x.get("impression") or 0, x.get("clicks") or 0,
                float(x.get("broad_order") or 0), float(x.get("broad_gmv") or 0),
                type="全店", status="投放中", goal="conv", shop=shop, brand=SHOP_BRAND.get(shop, MULTI))

# ---------- 整理輸出 ----------
used = sorted({(p, cid) for (_, p, cid) in rows})
order = {p["key"]: i for i, p in enumerate(PLATFORMS)}
used.sort(key=lambda k: (order.get(k[0], 99), k[1]))
clist, idx = [], {}
for k in used:
    c = camps[k]
    name = c.get("raw", c.get("name", k[1]))
    brand = c.get("brand") if k[0] == "shopee" else brand_of(name)
    be, est = be_of(k[0], brand, c.get("shop"))
    idx[k] = len(clist)
    clist.append({"p": k[0], "id": k[1], "raw": name, "name": short_name(k[0], name), "brand": brand,
                  "goal": c.get("goal", "conv"), "type": c.get("type", ""), "status": c.get("status", ""),
                  "be": be, "beEst": est, **({"shop": c["shop"]} if c.get("shop") else {})})
out_rows = [[d, idx[(p, cid)], *v] for (d, p, cid), v in sorted(rows.items())]


# ====================================================================
# 第二層資料：素材、商品、實際營收、GA4、異動紀錄
# ====================================================================
def load(fn):
    j = json.load(open(fn, encoding="utf-8"))
    if isinstance(j, dict) and set(j) == {"result"}:      # 連接器大回傳落檔時外面多包一層
        j = j["result"]
        if isinstance(j, str):
            j = json.loads(j)
    return j


CANON = {b.lower(): b for b in list(BRAND_BE) + [b for _, b in BRAND_RULES]}
CANON.update({"audio-technica": "Audio-Technica", "鐵三角": "Audio-Technica", "jbl": "JBL", "tech21": "Tech21",
              "keysmart": "KeySmart", "oneodio": "OneOdio", "harman kardon": "Harman Kardon", "apple": "Apple",
              "瑞士skross": "SKROSS", "earfun": "EarFun", "myfirst": "myFirst", "jlab": "JLab", "iclever": "iClever"})


def canon(b):
    b = (b or "").strip()
    if not b:
        return MULTI
    if b.lower() in CANON:
        return CANON[b.lower()]
    return b if any(ch.isupper() for ch in b) else b.title()


camp_of = {(c["p"], c["id"]): c for c in clist}

# ---------- 素材層級（Meta 廣告、Google 素材群組）：每日 ----------
cre_items, cre_rows = {}, {}
oc = (old.get("creatives") or {})
for d, i, *v in oc.get("rows", []):
    it = oc["items"][i]
    cre_items[(it["p"], it["id"])] = dict(it)
    cre_rows[(d, it["p"], it["id"])] = v


def act(m, key, field="actions"):
    for a in m.get(field) or []:
        if a.get("action_type") == key:
            return float(a.get("value") or 0)
    return 0.0


for fn in files("metaads"):
    j, n = load(fn), 0
    for acct in j.get("results", []):
        for s_ in acct.get("segmented_metrics", []):
            m = s_["metrics"]
            sp, im = float(m.get("spend") or 0), int(float(m.get("impressions") or 0))
            if not (sp or im):
                continue
            k = ("meta", str(s_["ad_id"]))
            cre_items[k] = {"p": "meta", "id": k[1], "name": s_.get("ad_name", ""), "sub": s_.get("adset_name", ""),
                            "cid": str(s_.get("campaign_id", "")), "kind": "廣告"}
            cre_rows[(s_["period"], *k)] = [round(sp, 2), im, int(float(m.get("clicks") or 0)),
                                           act(m, "purchase"), round(act(m, "purchase", "action_values"), 2),
                                           act(m, "add_to_cart"), act(m, "initiate_checkout")]
            n += 1
    print("metaads", os.path.basename(fn), n)

for fn in files("gassetgroup"):
    j = load(fn)
    for r in j.get("results", []):
        ag, m = r["assetGroup"], r["metrics"]
        k = ("google", str(ag["id"]))
        cre_items[k] = {"p": "google", "id": k[1], "name": ag.get("name", ""), "sub": "",
                        "cid": str(r["campaign"]["id"]), "kind": "素材群組"}
        cre_rows[(r["segments"]["date"], *k)] = [round(int(m.get("costMicros", 0)) / 1e6, 2), int(m.get("impressions", 0)),
                                                int(m.get("clicks", 0)), round(float(m.get("conversions", 0)), 2),
                                                round(float(m.get("conversionsValue", 0)), 2), 0, 0]
    print("gassetgroup", os.path.basename(fn), j.get("total_results"))

cre_list, cre_idx = [], {}
for k in sorted({(p, i) for (_, p, i) in cre_rows}):
    it = cre_items[k]
    c = camp_of.get((it["p"], it["cid"]))
    brand = c["brand"] if c else brand_of(it["name"])
    be, est = (c["be"], c["beEst"]) if c else be_of(it["p"], brand)
    cre_idx[k] = len(cre_list)
    cre_list.append({"p": it["p"], "id": it["id"], "name": it["name"], "sub": it.get("sub", ""), "cid": it["cid"],
                     "kind": it.get("kind", ""), "camp": c["name"] if c else "", "brand": brand,
                     "goal": c["goal"] if c else "conv", "be": be, "beEst": est})
cre_out = [[d, cre_idx[(p, i)], *v] for (d, p, i), v in sorted(cre_rows.items())]

# ---------- 商品層級：固定兩個視窗（近 7 天、近 30 天）----------
maxd = max(d for d, _, _ in rows)
def minus(d, n):
    return (datetime.date.fromisoformat(d) - datetime.timedelta(days=n)).isoformat()
prod_old = old.get("products") or {}
wins = dict(prod_old.get("windows") or {"w7": [minus(maxd, 6), maxd], "w30": [minus(maxd, 29), maxd]})
prod = {(it["p"], it["id"]): dict(it) for it in prod_old.get("items", [])}
Z = [0, 0, 0, 0, 0]

gfiles = {w: files(pre) for w, pre in (("w7", "gproduct7"), ("w30", "gproduct30"))}
if any(gfiles.values()):
    prod = {k: v for k, v in prod.items() if k[0] != "google"}      # 有新檔就整批換掉
    for w, fl in gfiles.items():
        if not fl:
            continue
        fn = fl[-1]
        m_ = re.search(r"_(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)", os.path.basename(fn))
        if m_:
            wins[w] = [m_.group(1), m_.group(2)]
        j = load(fn)
        for r in j.get("results", []):
            sg, m = r.get("segments") or {}, r["metrics"]
            pid = sg.get("productItemId")
            if not pid:
                continue
            pid = pid.split(":")[0]          # 官網目錄的編號是「商品:規格」，同商品不同顏色併成一列
            k = ("google", pid)
            brand = canon(sg.get("productBrand"))
            be, est = be_of("google", brand)
            it = prod.setdefault(k, {"p": "google", "id": pid, "name": sg.get("productTitle") or pid, "brand": brand,
                                     "be": be, "beEst": est, "w7": list(Z), "w30": list(Z)})
            a = it[w]
            a[0] += int(m.get("costMicros", 0)) / 1e6; a[1] += int(m.get("impressions", 0)); a[2] += int(m.get("clicks", 0))
            a[3] += float(m.get("conversions", 0)); a[4] += float(m.get("conversionsValue", 0))
        print("gproduct", w, os.path.basename(fn), j.get("total_results"))

sfiles = []
for fn in sorted(glob.glob(os.path.join(SHOPEE_DIR, "shopee_ads_20*.json")), key=os.path.getmtime):
    try:
        j = json.load(open(fn, encoding="utf-8"))
    except Exception:
        continue
    if any(isinstance(v.get("campaign_daily"), list) and v["campaign_daily"] for v in (j.get("shops") or {}).values()) \
            and j.get("end", "") >= wins["w30"][1] and j.get("start", "9") <= wins["w30"][0]:
        sfiles.append((fn, j))
if sfiles:
    fn, j = sfiles[-1]
    prod = {k: v for k, v in prod.items() if k[0] != "shopee"}
    n = 0
    for shop, v in j["shops"].items():
        for c in v.get("campaign_daily") or []:
            name = re.sub(r"\s*\[\d+\]\s*$", "", c.get("ad_name") or str(c.get("campaign_id")))
            mb = re.match(r"\s*【\s*(.+?)\s*】", name)
            brand = "Cricut" if shop == "cricut" else (canon(mb.group(1)) if mb else brand_of(name))
            be, est = be_of("shopee", brand, shop)
            it = {"p": "shopee", "id": f"{shop}:{c['campaign_id']}", "name": name, "brand": brand, "be": be, "beEst": est,
                  "w7": list(Z), "w30": list(Z)}
            for x in c.get("metrics_list") or []:
                dd, mm, yy = x["date"].split("-"); d = f"{yy}-{mm}-{dd}"
                for w in ("w7", "w30"):
                    if wins[w][0] <= d <= wins[w][1]:
                        a = it[w]
                        a[0] += float(x.get("expense") or 0); a[1] += x.get("impression") or 0; a[2] += x.get("clicks") or 0
                        a[3] += float(x.get("broad_order") or 0); a[4] += float(x.get("broad_gmv") or 0)
            if it["w30"][0] > 0:
                prod[("shopee", it["id"])] = it; n += 1
    print("shopee 商品廣告", os.path.basename(fn), n)
prod_list = []
for it in sorted(prod.values(), key=lambda x: -x["w30"][0]):
    if it["w30"][0] <= 0 and it["w7"][0] <= 0:
        continue
    for w in ("w7", "w30"):
        it[w] = [round(it[w][0], 2), int(it[w][1]), int(it[w][2]), round(it[w][3], 2), round(it[w][4], 2)]
    prod_list.append(it)

# ---------- 實際營收（BigQuery）----------
store = {}
for r in old.get("store", []):          # 舊格式 [日期, 官網營收, 官網毛利, 蝦皮營收, 蝦皮毛利] 只留營收
    store[r[0]] = [r[1], r[3]] if len(r) == 5 else [r[1], r[2]]
fn = os.path.join(RAW, "store_bq.json")
if os.path.exists(fn):
    for d, k, rev, gp in load(fn)["rows"]:
        store.setdefault(d, [0, 0])[0 if k == "web" else 1] = rev
# 這個檔會放上公開網址：只留算整體 ROAS 需要的營收，毛利不輸出
store_out = [[d, *v] for d, v in sorted(store.items())]      # [日期, 官網營收, 蝦皮營收]

# ---------- GA4 ----------
GA_GROUP = {"Paid Social": "付費社群（Meta、TikTok）", "Cross-network": "Google PMax", "Paid Search": "Google 搜尋",
            "Paid Shopping": "Google 購物", "Paid Other": "其他付費", "Paid Video": "其他付費", "Display": "其他付費"}
ga_old = old.get("ga4") or {}
funnel = {r[0]: r[1:] for r in ga_old.get("funnel", [])}
nvr = {(r[0], r[1], r[2]): r[3:] for r in ga_old.get("nvr", [])}
fn = os.path.join(RAW, "ga4.json")
if os.path.exists(fn):
    j = load(fn)
    for r in j["funnel"]:
        funnel[r[0]] = [int(r[1]), int(r[2]), int(r[3]), int(r[4]), round(r[5])]
    fresh = {}
    for d, nv, ch, se, od, rev in j["nvr"]:
        if nv not in ("new", "returning"):
            continue
        k = (d, 0 if nv == "new" else 1, GA_GROUP.get(ch, "非付費"))
        a = fresh.setdefault(k, [0, 0, 0]); a[0] += se; a[1] += od; a[2] += rev
    for k, a in fresh.items():
        nvr[k] = [int(a[0]), int(a[1]), round(a[2])]
ga_out = {"funnel": [[d, *v] for d, v in sorted(funnel.items())],      # [日期, 工作階段, 加購, 結帳, 訂單, 營收]
          "nvr": [[*k, *v] for k, v in sorted(nvr.items())]}            # [日期, 0新/1回訪, 管道, 工作階段, 訂單, 營收]

# ---------- 異動紀錄（手動維護 events.json）----------
ev_fn = os.path.join(HERE, "events.json")
events = json.load(open(ev_fn, encoding="utf-8")) if os.path.exists(ev_fn) else []

through = {}
for d, p, _ in rows:
    through[p] = max(through.get(p, ""), d)
plats = []
for p in PLATFORMS:
    q = dict(p)
    if p["key"] in through:
        q["through"] = through[p["key"]]
    plats.append(q)

out = {
    "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    "usd_twd": USD_TWD, "account_be": ACCOUNT_BE,
    "platforms": plats,
    "campaigns": clist,
    "rows": out_rows,       # [日期, 活動索引, 花費, 曝光, 點擊, 轉換數, 轉換金額]（金額皆為台幣）
    "creatives": {"items": cre_list, "rows": cre_out},   # rows: [日期, 素材索引, 花費, 曝光, 點擊, 訂單, 營收, 加購, 結帳]
    "products": {"windows": wins, "items": prod_list},   # w7/w30: [花費, 曝光, 點擊, 訂單, 營收]
    "store": store_out,
    "ga4": ga_out,
    "events": events,
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
tmp = OUT + ".tmp"
json.dump(out, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
os.replace(tmp, OUT)

tot = {}
for d, ci, sp, im, ck, cv, val in out_rows:
    a = tot.setdefault(clist[ci]["p"], [0, 0, "9", ""])
    a[0] += sp; a[1] += val; a[2] = min(a[2], d); a[3] = max(a[3], d)
for p, a in tot.items():
    print(f"{p:8s} {a[2]} ~ {a[3]}  花費 {a[0]:>10,.0f}  營收 {a[1]:>11,.0f}  ROAS {a[1]/a[0] if a[0] else 0:.2f}")
print("素材", len(cre_list), "列", len(cre_out), "| 商品", len(prod_list), "| 實際營收天數", len(store_out), "| GA4 天數", len(ga_out["funnel"]), "| 異動", len(events))
print("活動", len(clist), "| 列", len(out_rows), "| saved ->", OUT, os.path.getsize(OUT), "bytes")
