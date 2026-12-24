# -*- coding: utf-8 -*-
"""廣告儀表板用：抓「實際營收」與官網 GA4 資料，存進原始資料夾（全部唯讀）。

用法：python fetch_store.py [起始日 YYYY-MM-DD] [原始資料夾]
  起始日預設 2026-10-01；原始資料夾預設 C:\\claude\\agent\\11-廣告投放監測\\dashboard_raw

產出：
  store_bq.json  BigQuery v_sales：官網（C00028）與蝦皮（C00022）每日含稅營收與毛利
  ga4.json       GA4 購物車（property 269842392）：每日漏斗、新舊訪客 × 流量管道
金鑰：%USERPROFILE%\\.claude\\secrets\\bq_sa.json、sa_key_full.json（不寫進程式、不輸出）
"""
import os, sys, io, json, datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
START = sys.argv[1] if len(sys.argv) > 1 else "2026-10-01"
RAW = sys.argv[2] if len(sys.argv) > 2 else r"C:\claude\agent\11-廣告投放監測\dashboard_raw"
SEC = os.path.join(os.path.expanduser("~"), ".claude", "secrets")
END = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
os.makedirs(RAW, exist_ok=True)


def save(name, obj):
    fn = os.path.join(RAW, name)
    json.dump(obj, open(fn + ".tmp", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    os.replace(fn + ".tmp", fn)
    print("saved", fn)


# ---------- BigQuery：實際營收 ----------
try:
    from google.cloud import bigquery
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_file(os.path.join(SEC, "bq_sa.json"))
    bq = bigquery.Client(project="igogo-sales-dw", credentials=creds, location="asia-east1")
    sql = """
      SELECT sale_date, cust_code, ROUND(SUM(total)) rev, ROUND(SUM(gross_profit)) gp
      FROM `igogo-sales-dw.sales.v_sales`
      WHERE cust_code IN ('C00028','C00022') AND sale_date >= @start
      GROUP BY sale_date, cust_code ORDER BY sale_date, cust_code"""
    job = bq.query(sql, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("start", "DATE", START)]))
    rows = [[str(r.sale_date), {"C00028": "web", "C00022": "shopee"}[r.cust_code], float(r.rev or 0), float(r.gp or 0)] for r in job.result()]
    save("store_bq.json", {"fetched": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "start": START,
                           "rows": rows})   # [日期, web|shopee, 含稅營收, 毛利]
    for k in ("web", "shopee"):
        x = [r for r in rows if r[1] == k]
        print(f"  {k:6s} {x[0][0]} ~ {x[-1][0]}  營收 {sum(r[2] for r in x):>12,.0f}  毛利 {sum(r[3] for r in x):>11,.0f}")
except Exception as e:      # 連不上就留舊檔，並說清楚
    print("::BigQuery 失敗，store_bq.json 未更新::", type(e).__name__, e)

# ---------- GA4：漏斗與新舊訪客 ----------
try:
    from google.oauth2 import service_account
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import RunReportRequest, DateRange, Dimension, Metric
    c = BetaAnalyticsDataClient(credentials=service_account.Credentials.from_service_account_file(
        os.path.join(SEC, "sa_key_full.json")))

    def run(dims, mets, limit=100000):
        r = c.run_report(RunReportRequest(property="properties/269842392",
            date_ranges=[DateRange(start_date=START, end_date=END)],
            dimensions=[Dimension(name=d) for d in dims], metrics=[Metric(name=m) for m in mets], limit=limit))
        return [[x.value for x in row.dimension_values] + [float(x.value) for x in row.metric_values] for row in r.rows]

    iso = lambda s: f"{s[:4]}-{s[4:6]}-{s[6:]}"
    funnel = sorted([iso(r[0])] + r[1:] for r in run(["date"], ["sessions", "addToCarts", "checkouts", "ecommercePurchases", "purchaseRevenue"]))
    nvr = sorted([iso(r[0])] + r[1:] for r in run(["date", "newVsReturning", "sessionDefaultChannelGroup"],
                                                  ["sessions", "ecommercePurchases", "purchaseRevenue"]))
    save("ga4.json", {"fetched": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "start": START, "end": END,
                      "funnel": funnel,   # [日期, 工作階段, 加入購物車, 開始結帳, 訂單, 營收]
                      "nvr": nvr})        # [日期, new|returning|(not set), 管道, 工作階段, 訂單, 營收]
    print(f"  GA4 {funnel[0][0]} ~ {funnel[-1][0]}  訂單 {sum(r[4] for r in funnel):,.0f}  營收 {sum(r[5] for r in funnel):,.0f}  新舊列數 {len(nvr)}")
except Exception as e:
    print("::GA4 失敗，ga4.json 未更新::", type(e).__name__, e)
