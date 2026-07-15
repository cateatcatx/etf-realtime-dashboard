const state = {
  data: null,
  selectedPair: null,
  timer: null,
  loading: false,
};

const els = {
  status: document.getElementById("status"),
  statusDot: document.getElementById("statusDot"),
  fxRate: document.getElementById("fxRate"),
  fxTime: document.getElementById("fxTime"),
  startDate: document.getElementById("startDate"),
  generatedAt: document.getElementById("generatedAt"),
  pairGrid: document.getElementById("pairGrid"),
  adrSymbol: document.getElementById("adrSymbol"),
  adrPremium: document.getElementById("adrPremium"),
  adrPrice: document.getElementById("adrPrice"),
  adrFairPrice: document.getElementById("adrFairPrice"),
  adrStockPrice: document.getElementById("adrStockPrice"),
  adrRatio: document.getElementById("adrRatio"),
  adrFx: document.getElementById("adrFx"),
  adrTime: document.getElementById("adrTime"),
  adrNote: document.getElementById("adrNote"),
  tabs: document.getElementById("tabs"),
  historyBody: document.getElementById("historyBody"),
  template: document.getElementById("pairTemplate"),
};

const COLORS = {
  up: "#f0655a",
  down: "#2fbf8f",
  line: "#4c9ffe",
  grid: "#263041",
  label: "#8b98ab",
};

function fmtNumber(value, digits = 3) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
  return Number(value).toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtPrice(value, currency) {
  if (currency === "HKD") return `HK$${fmtNumber(value, 3)}`;
  if (currency === "USD") return `$${fmtNumber(value, 2)}`;
  return `₩${fmtNumber(value, 0)}`;
}

function fmtPct(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
  const sign = Number(value) > 0 ? "+" : "";
  return `${sign}${fmtNumber(value, 2)}`;
}

function fmtSigned(value, suffix = "") {
  const text = fmtPct(value);
  return text === "--" ? text : `${text}${suffix}`;
}

function fmtFxMode(mode) {
  if (mode === "fixed_hk_close" || mode === "fixed_16h") return "16:10固定";
  if (mode === "realtime") return "实时";
  return "";
}

function setSigned(el, value, suffix = "") {
  el.textContent = fmtSigned(value, suffix);
  el.classList.toggle("positive", Number(value) > 0);
  el.classList.toggle("negative", Number(value) < 0);
}

function signedClass(value) {
  return Number(value) > 0 ? "positive" : Number(value) < 0 ? "negative" : "";
}

function rowTypeLabel(row) {
  if (row.type === "live") return `${row.source || "实时估算"} / 基准 ${row.baseDate}`;
  return row.source || (row.type === "official" ? "CSOP官方NAV" : "估算");
}

function setStatus(text, level) {
  els.status.textContent = text;
  els.statusDot.className = `dot ${level || ""}`;
}

function drawSparkline(canvas, rows) {
  const cssWidth = canvas.clientWidth || 640;
  const cssHeight = canvas.clientHeight || 150;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = cssWidth * dpr;
  canvas.height = cssHeight * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, cssWidth, cssHeight);

  const values = rows.map((row) => Number(row.premiumPct));
  if (!values.length) return;
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 0);
  const span = max - min || 1;
  const padX = 14;
  const padTop = 16;
  const padBottom = 24;
  const plotH = cssHeight - padTop - padBottom;
  const xStep = values.length > 1 ? (cssWidth - padX * 2) / (values.length - 1) : 0;
  const x = (index) => padX + index * xStep;
  const y = (value) => padTop + plotH - ((value - min) / span) * plotH;

  ctx.strokeStyle = COLORS.grid;
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(padX, y(0));
  ctx.lineTo(cssWidth - padX, y(0));
  ctx.stroke();
  ctx.setLineDash([]);

  const gradient = ctx.createLinearGradient(0, padTop, 0, cssHeight - padBottom);
  gradient.addColorStop(0, "rgba(76, 159, 254, 0.28)");
  gradient.addColorStop(1, "rgba(76, 159, 254, 0)");
  ctx.fillStyle = gradient;
  ctx.beginPath();
  ctx.moveTo(x(0), y(0));
  values.forEach((value, index) => ctx.lineTo(x(index), y(value)));
  ctx.lineTo(x(values.length - 1), y(0));
  ctx.closePath();
  ctx.fill();

  ctx.strokeStyle = COLORS.line;
  ctx.lineWidth = 2.5;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.beginPath();
  values.forEach((value, index) => {
    if (index === 0) ctx.moveTo(x(index), y(value));
    else ctx.lineTo(x(index), y(value));
  });
  ctx.stroke();

  ctx.font = "10px Inter, 'Segoe UI', sans-serif";
  ctx.textAlign = "center";
  values.forEach((value, index) => {
    const px = x(index);
    const py = y(value);
    const isLast = index === values.length - 1;
    ctx.fillStyle = value >= 0 ? COLORS.up : COLORS.down;
    ctx.beginPath();
    ctx.arc(px, py, isLast ? 4.5 : 3, 0, Math.PI * 2);
    ctx.fill();
    if (isLast) {
      ctx.strokeStyle = "rgba(255,255,255,0.85)";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    ctx.fillStyle = value >= 0 ? COLORS.up : COLORS.down;
    const labelY = py - 8 < padTop ? py + 14 : py - 8;
    ctx.fillText(fmtSigned(value, "%"), px, labelY);

    ctx.fillStyle = COLORS.label;
    ctx.fillText((rows[index].date || "").slice(5), px, cssHeight - 8);
  });
}

function renderPairs(data) {
  els.pairGrid.innerHTML = "";
  data.pairs.forEach((pair) => {
    const card = els.template.content.firstElementChild.cloneNode(true);
    card.querySelector(".pair-name").textContent = pair.name;
    card.querySelector(".pair-symbols").textContent = `${pair.etf.code} / ${pair.stock.code}`;

    const score = card.querySelector(".score");
    setSigned(score, pair.premiumPct, "%");
    card.querySelector(".score-label").textContent =
      pair.premiumSource === "实时估算" ? "实时估算溢价率" : "官方/估算溢价率";

    card.querySelector(".etf-price").textContent = fmtPrice(pair.etf.quote.last, "HKD");
    const stockQuote = pair.stock.quote;
    const stockEl = card.querySelector(".stock-price");
    stockEl.textContent = fmtPrice(stockQuote.last, "KRW");
    if (stockQuote.priceSource === "NXT") {
      const tag = document.createElement("em");
      tag.className = "src-tag";
      tag.textContent = "NXT";
      stockEl.appendChild(tag);
    }
    card.querySelector(".nav-hkd").textContent = fmtPrice(pair.navHkd, "HKD");
    card.querySelector(".premium-source").textContent = pair.premiumSource || "--";
    setSigned(card.querySelector(".market-ret"), pair.marketReturnPct, "%");
    setSigned(card.querySelector(".under-double"), pair.underlyingDoubleReturnPct, "%");

    els.pairGrid.appendChild(card);
    drawSparkline(card.querySelector(".sparkline"), pair.rows);
  });
}

function renderAdr(adr) {
  if (!adr || adr.error || adr.premiumPct === null || adr.premiumPct === undefined) {
    els.adrPremium.textContent = "--";
    els.adrPremium.classList.remove("positive", "negative");
    els.adrNote.textContent = `ADR 行情暂不可用${adr?.error ? `：${adr.error}` : ""}`;
    return;
  }

  els.adrSymbol.textContent = `${adr.ticker} / 000660.KS`;
  setSigned(els.adrPremium, adr.premiumPct, "%");
  els.adrPrice.textContent = fmtPrice(adr.adrPriceUsd, "USD");
  els.adrFairPrice.textContent = fmtPrice(adr.fairPriceUsd, "USD");
  els.adrStockPrice.textContent = fmtPrice(adr.stockPriceKrw, "KRW");
  els.adrRatio.textContent = adr.ratioText;
  els.adrFx.textContent = fmtNumber(adr.krwPerUsd, 2);
  const sessionTag = adr.adrSession ? `（${adr.adrSession}）` : "";
  els.adrTime.textContent = `${new Date(adr.adrTimeHkt).toLocaleString("zh-CN", { hour12: false })}${sessionTag}`;
  els.adrNote.textContent = `理论价 = 正股(KRW) × KRW/HKD ÷ USD/HKD ÷ ${adr.ratio}；行情含隔夜盘/盘前盘后；数据源 ${adr.source}（${adr.exchange}）`;
}

function renderTabs(data) {
  if (!state.selectedPair && data.pairs.length) state.selectedPair = data.pairs[0].id;
  els.tabs.innerHTML = "";
  data.pairs.forEach((pair) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `tab${pair.id === state.selectedPair ? " active" : ""}`;
    button.textContent = pair.name;
    button.addEventListener("click", () => {
      state.selectedPair = pair.id;
      renderHistory(state.data);
      renderTabs(state.data);
    });
    els.tabs.appendChild(button);
  });
}

function renderHistory(data) {
  const pair = data.pairs.find((item) => item.id === state.selectedPair) || data.pairs[0];
  if (!pair) return;
  els.historyBody.innerHTML = "";
  pair.rows.forEach((row) => {
    const tr = document.createElement("tr");
    if (row.type === "live") tr.className = "live-row";
    const type = rowTypeLabel(row);
    tr.innerHTML = `
      <td>${row.date}</td>
      <td><span class="source-pill ${row.type}">${type}</span></td>
      <td>${fmtPrice(row.etfPrice, "HKD")}</td>
      <td>${fmtPrice(row.navHkd, "HKD")}</td>
      <td class="${signedClass(row.underlyingDoubleReturnPct)}">${fmtSigned(row.underlyingDoubleReturnPct, "%")}</td>
      <td class="${signedClass(row.premiumPct)}">${fmtSigned(row.premiumPct, "%")}</td>
      <td class="${signedClass(row.marketReturnPct)}">${fmtSigned(row.marketReturnPct, "%")}</td>
      <td class="${signedClass(row.basePremiumPct)}">${fmtSigned(row.basePremiumPct, "%")}</td>
      <td>${fmtNumber(row.fx, 7)} <span class="muted">${row.fxTimeHkt}${row.fxMode ? ` ${fmtFxMode(row.fxMode)}` : ""}</span></td>
    `;
    els.historyBody.appendChild(tr);
  });
}

function render(data) {
  state.data = data;
  els.fxRate.textContent = fmtNumber(data.fx.rate, 7);
  els.fxTime.textContent = `${new Date(data.fx.timeHkt).toLocaleString("zh-CN", { hour12: false })} ${fmtFxMode(data.fx.mode)}`;
  els.startDate.textContent = data.startDate;
  els.generatedAt.textContent = `刷新 ${new Date(data.generatedAt).toLocaleTimeString("zh-CN", { hour12: false })}`;
  renderPairs(data);
  renderAdr(data.hynixAdr);
  renderTabs(data);
  renderHistory(data);
}

async function refresh() {
  if (state.loading) return;
  state.loading = true;
  if (!state.data) setStatus("更新中", "warn");
  try {
    const response = await fetch("/api/snapshot", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    render(data);
    if (data.stale) setStatus("使用上一笔成功数据", "warn");
    else setStatus("实时更新中", "ok");
  } catch (error) {
    setStatus(`更新失败: ${error.message}`, "err");
  } finally {
    state.loading = false;
  }
}

window.addEventListener("resize", () => {
  if (state.data) renderPairs(state.data);
});

refresh();
state.timer = window.setInterval(refresh, 1000);
