import requests,re
H={"User-Agent":"Mozilla/5.0"}
def t(name,url,**k):
    try:
        r=requests.get(url,headers=H,timeout=25,**k); print("@@",name,r.status_code,len(r.content),repr(r.text[:300])); return r
    except Exception as e: print("@@",name,"ERR",type(e).__name__,str(e)[:150])
t("bis","https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.US+XM+GB+JP+AU+NZ+CA+CH+SE+NO+MX+ZA+PL",params=dict(startPeriod="2026-12-01",format="csv"))
t("bis1","https://stats.bis.org/api/v1/data/WS_CBPOL/D.US+XM/all",params=dict(startPeriod="2026-12-01",format="csv"))
r=t("cot","https://publicreporting.cftc.gov/resource/6dca-aqww.json",params={"$select":"cftc_contract_market_code,market_and_exchange_names,report_date_as_yyyy_mm_dd,open_interest_all,noncomm_positions_long_all,noncomm_positions_short_all","$where":"report_date_as_yyyy_mm_dd>'2026-12-10' and cftc_contract_market_code in('099741','097741','096742','232741','112741','092741','090741','095741','122741','088691','084691','076651','075651','085692','067651','023651','002602','001602','005602','020601','043602','133741')","$limit":60})
if r is not None and r.ok:
    for x in r.json(): print("@@",x["cftc_contract_market_code"],x["market_and_exchange_names"],x["report_date_as_yyyy_mm_dd"][:10],x["open_interest_all"])
for s in ("EURUSD=X","GLD","UNG","CPER","^IRX","USDMXN=X"):
    r=requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}",params=dict(period1=1136073600,period2=1798000000,interval="1d",events="div,split"),headers=H,timeout=30).json()["chart"]["result"][0]
    q=r["indicators"]["quote"][0]; ts=r["timestamp"]; c=q["close"]; o=q["open"]
    import datetime as d
    g=[abs(o[i]/c[i-1]-1) for i in range(1,len(c)) if o[i] and c[i-1]]
    print("@@",s,len(ts),d.datetime.fromtimestamp(ts[0],d.UTC),d.datetime.fromtimestamp(ts[-1],d.UTC),r["meta"]["exchangeTimezoneName"],"gap med",sorted(g)[len(g)//2],"max",max(g), "adj" in str(r["indicators"].keys()))
t("arxiv","https://export.arxiv.org/api/query?search_query=cat:q-fin.TR+AND+(all:cryptocurrency+OR+all:bitcoin)&sortBy=submittedDate&sortOrder=descending&max_results=2")
t("bisrss","https://www.bis.org/doclist/wppubls.rss")
