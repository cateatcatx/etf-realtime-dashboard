# 2x ETF 实时溢价监控

实时监控港股 2x 杠杆 ETF（CSOP SK海力士 7709.HK / 三星电子 7747.HK）相对官方 NAV 的溢价率，以及 SK 海力士 ADR 对韩国正股的溢折价。

## 功能

- **ETF 溢价率**：官方 NAV 优先（CSOP 官网），缺失日按正股日内涨幅 ×2 实时估算；
- **正股实时价**：Naver 行情，海力士支持 NXT（Nextrade）盘前/盘后时段实时价；
- **ADR 溢折价**：TradingView 行情（含美股隔夜盘、盘前、盘后），按 KRW/HKD 与 USD/HKD 实时汇率折算理论价；
- **历史明细**：最近 7 个交易日的溢价率、ETF 涨幅、正股×2 涨幅对比，港股日线在东方财富接口不可用时自动切换 TradingView。

## 本地运行

```bash
pip install -r requirements.txt
python server.py            # http://127.0.0.1:8765
```

可选参数/环境变量：`--port` / `PORT`，`--host` / `HOST`。

## 公网部署（Render 免费套餐）

仓库根目录已含 `render.yaml`：

1. 打开 <https://dashboard.render.com>，用 GitHub 登录；
2. New → Blueprint，选择本仓库；
3. 部署完成后即获得 `https://<name>.onrender.com` 公网地址。

也可以用 `Dockerfile` 部署到任何支持容器的平台（Fly.io、Railway、自有 VPS 等）。

## 数据源

TradingView（ADR、汇率、港股日线兜底）· Naver Finance（韩股 KRX/NXT）· CSOP 官网（NAV）· 东方财富（港股日线）· 新浪财经（港股实时）

数据仅供参考，不构成投资建议。
