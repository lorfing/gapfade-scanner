import requests,lzma,struct,time,json
H={"User-Agent":"Mozilla/5.0"}
def t(name,url,**k):
    try:
        r=requests.get(url,headers=H,timeout=30,**k); print(name,r.status_code,len(r.content),repr(r.content[:160])); return r
    except Exception as e: print(name,"ERR",type(e).__name__,str(e)[:150])
def duk(s,y,m,side="BID"):
    r=t(f"duk {s} {y}/{m} {side}",f"https://datafeed.dukascopy.com/datafeed/{s}/{y}/{m:02d}/{side}_candles_hour_1.bi5")
    if r is not None and r.ok and r.content:
        d=lzma.decompress(r.content); n=len(d)//24; print("  bars",n,struct.unpack(">5If",d[:24]),struct.unpack(">5If",d[-24:]))
t0=time.time()
for s in "EURUSD USDJPY GBPUSD AUDUSD USDCHF USDCAD NZDUSD EURJPY EURGBP USDMXN USDZAR USDTRY USDNOK USDSEK USDCNH USDPLN XAUUSD XAGUSD LIGHTCMDUSD BRENTCMDUSD GASCMDUSD DIESELCMDUSD COPPERCMDUSD COCOACMDUSD COFFEECMDUSX COTTONCMDUSX SUGARCMDUSD SOYBEANCMDUSX OJUICECMDUSX XPTCMDUSD XPDCMDUSD BUNDTREUR USTBONDTRUSD UKGILTTRGBP BTCUSD VOLIDXUSD DOLLARIDXUSD USA500IDXUSD".split(): duk(s,2019,2)
duk("EURUSD",2026,10); duk("EURUSD",2026,11); duk("EURUSD",2016,0,"ASK"); duk("LIGHTCMDUSD",2016,0); duk("GASCMDUSD",2016,0)
print("time",time.time()-t0)
for s in ("GC=F","CL=F","NG=F","EURUSD=X","KC=F","ZN=F","6E=F"): t("yahoo "+s,f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=10y&interval=1d")
t("fred","https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS2")
t("ecb","https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?format=csvdata&lastNObservations=3")
t("cot","https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=1")
t("binance vision","https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-12-22.zip")
t("binance api","https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=2")
t("binance fapi","https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=2")
t("okx","https://www.okx.com/api/v5/public/funding-rate-history?instId=BTC-USDT-SWAP&limit=2")
t("coinbase","https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600")
t("kraken","https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=60")
t("stooq","https://stooq.com/q/d/l/?s=xauusd&i=d")
t("eia","https://ir.eia.gov/ngs/ngs.html")
