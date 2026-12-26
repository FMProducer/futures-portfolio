import requests

url = "https://fapi.binance.com/fapi/v1/exchangeInfo"
response = requests.get(url, timeout=10)
response.raise_for_status()

symbols = sorted([
    s["symbol"] for s in response.json()["symbols"]
    if s["quoteAsset"] == "USDT"
    and s["status"] == "TRADING"
    and s["contractType"] == "PERPETUAL"
])

with open("binance_usdt_perp.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(symbols))

print(f"Сохранено {len(symbols)} тикеров в binance_usdt_perp.txt")
