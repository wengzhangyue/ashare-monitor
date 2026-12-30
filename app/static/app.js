/* A-Share Top/Bottom Regime Monitor Frontend */

const state = {
  overview: null,
  selectedCode: 'sh000300',
  chartYears: 5,
  mainChart: null,
  btEquityChart: null,
  config: null,
};

function showToast(msg, duration = 3400) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.remove('show'), duration);
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json();
  if (!res.ok || data.error) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function fmtNum(v, digits = 2, suffix = '') {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
  return `${Number(v).toFixed(digits)}${suffix}`;
}

function fmtPct(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '--';
  const n = Number(v);
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`;
}

function scoreColor(score) {
  if (score <= 20) return '#00e676';
  if (score <= 32) return '#22d3ee';
  if (score >= 80) return '#ef4444';
  if (score >= 68) return '#f59e0b';
  return '#94a3b8';
}

function toneClass(tone) {
  return `tone-${tone || 'neutral'}`;
}

const LEVEL_LABELS = {
  BOTTOM_EXTREME: '极度底部 · 黄金坑',
  BOTTOM_WATCH: '底部关注 · 低估区',
  NEUTRAL: '中性震荡 · 正常区',
  TOP_WATCH: '顶部警戒 · 过热区',
  TOP_EXTREME: '极度顶部 · 泡沫警报',
};

function levelLabel(lv) {
  return LEVEL_LABELS[lv] || lv;
}

function heatWord(val) {
  if (val <= 20) return '极冷/便宜';
  if (val <= 35) return '偏冷/低估';
  if (val >= 80) return '极热/偏贵';
  if (val >= 65) return '偏热/警戒';
  return '中性';
}

function switchTab(tab) {
  document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tab}`));
  if (tab === 'overview' && state.mainChart) {
    setTimeout(() => state.mainChart.resize(), 60);
  }
  if (tab === 'backtest') {
    if (!state.btLoaded) runBacktestUI();
    if (state.btEquityChart) setTimeout(() => state.btEquityChart.resize(), 60);
  }
  if (tab === 'alerts') {
    loadAlerts();
  }
  if (tab === 'methodology') {
    renderLiveCalculation(document.getElementById('logicIndexSelect')?.value || state.selectedCode);
  }
}

/* ---------- Tabs ---------- */
function initTabs() {
  document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });
}

/* ---------- Overview ---------- */
async function loadOverview(forceRefresh = false) {
  const pill = document.getElementById('statusPill');
  const btnRefresh = document.getElementById('btnRefresh');
  btnRefresh.disabled = true;
  pill.textContent = forceRefresh ? '正在通过 AKShare 刷新行情...' : '正在加载市场状态...';

  try {
    const data = await apiFetch(`/api/overview${forceRefresh ? '?refresh=1' : ''}`);
    state.overview = data;

    // Hero market temperature
    const mScore = Number(data.market.score || 50);
    document.getElementById('marketScore').textContent = mScore.toFixed(1);
    document.getElementById('marketScore').style.color = scoreColor(mScore);
    const badge = document.getElementById('marketBadge');
    badge.textContent = data.market.level_label;
    badge.className = `badge ${toneClass(data.market.tone)}`;
    document.getElementById('marketMarker').style.left = `${Math.max(1, Math.min(99, mScore))}%`;

    const cn10yStr = data.market.cn10y !== null && data.market.cn10y !== undefined
      ? `${Number(data.market.cn10y).toFixed(2)}%`
      : '暂无';
    document.getElementById('marketBreadth').textContent = data.market.breadth_note || '';
    document.getElementById('marketMeta').textContent =
      `10Y国债收益率：${cn10yStr} | 数据源：${data.data_source_summary || 'AKShare'} | 最近交易日：${data.market.trade_date || '--'}`;

    pill.textContent = `更新时间 ${data.updated_at}`;

    // Populate backtest & methodology index dropdowns if empty
    const btSel = document.getElementById('btIndex');
    const logicSel = document.getElementById('logicIndexSelect');
    if (btSel.options.length === 0) {
      data.indices.forEach((idx) => {
        const opt = document.createElement('option');
        opt.value = idx.code;
        opt.textContent = `${idx.name} (${idx.code})`;
        if (idx.code === state.selectedCode) opt.selected = true;
        btSel.appendChild(opt);
      });
    }
    if (logicSel && logicSel.options.length === 0) {
      data.indices.forEach((idx) => {
        const opt = document.createElement('option');
        opt.value = idx.code;
        opt.textContent = `${idx.name} (${idx.code})`;
        if (idx.code === state.selectedCode) opt.selected = true;
        logicSel.appendChild(opt);
      });
    }

    renderIndexCards(data.indices);
    if (!data.indices.some((i) => i.code === state.selectedCode) && data.indices.length > 0) {
      state.selectedCode = data.indices[0].code;
    }
    await selectIndex(state.selectedCode);
  } catch (err) {
    pill.textContent = '数据加载失败';
    showToast(`加载行情失败：${err.message}`, 5000);
  } finally {
    btnRefresh.disabled = false;
  }
}

function renderIndexCards(indices) {
  const container = document.getElementById('indexCards');
  container.innerHTML = '';
  indices.forEach((idx) => {
    const card = document.createElement('div');
    card.className = `index-card${idx.code === state.selectedCode ? ' selected' : ''}`;
    card.dataset.code = idx.code;

    const pct = idx.pct_change;
    const pctClass = pct === null ? '' : pct >= 0 ? 'up' : 'down';
    const tagsHtml = (idx.tags || []).slice(0, 2).map((t) => `<span class="mini-tag">${t}</span>`).join('');

    card.innerHTML = `
      <div class="index-card-top">
        <div>
          <div class="index-name">${idx.name}</div>
          <div class="index-code">${idx.code} · ${idx.style}</div>
        </div>
        <div class="index-score" style="color:${scoreColor(idx.score)}">${fmtNum(idx.score, 1)}°</div>
      </div>
      <div class="index-price-row">
        <strong>${fmtNum(idx.close, 2)}</strong>
        <span class="${pctClass}">${fmtPct(pct)}</span>
      </div>
      <div><span class="badge ${toneClass(idx.tone)}">${idx.level_label}</span></div>
      <div class="tags-wrap">${tagsHtml || '<span class="mini-tag">常规震荡</span>'}</div>
    `;
    card.addEventListener('click', () => selectIndex(idx.code));
    container.appendChild(card);
  });
}

async function selectIndex(code) {
  state.selectedCode = code;
  document.querySelectorAll('.index-card').forEach((c) => {
    c.classList.toggle('selected', c.dataset.code === code);
  });

  const idxItem = (state.overview?.indices || []).find((i) => i.code === code);
  if (idxItem) {
    renderFactorPanel(idxItem);
    const logicSel = document.getElementById('logicIndexSelect');
    if (logicSel) logicSel.value = code;
    renderLiveCalculation(code);
  }

  try {
    const detail = await apiFetch(`/api/index/${encodeURIComponent(code)}?years=${state.chartYears}`);
    document.getElementById('mainChartTitle').textContent =
      `${detail.index.name} (${detail.index.code}) 走势与顶底预警区间叠加图`;
    document.getElementById('zonesTableTitle').textContent =
      `${detail.index.name} · 近${state.chartYears}年识别出的历史顶底区间一览`;
    renderMainChart(detail);
    renderZoneEpisodesTable('overviewZonesBody', detail.zone_episodes || []);
  } catch (err) {
    showToast(`加载指数详情失败：${err.message}`);
  }
}

const ZONE_FILL_COLORS = {
  BOTTOM_EXTREME: 'rgba(0, 230, 118, 0.34)',
  BOTTOM_WATCH: 'rgba(34, 211, 238, 0.14)',
  TOP_WATCH: 'rgba(245, 158, 11, 0.16)',
  TOP_EXTREME: 'rgba(239, 68, 68, 0.34)',
};

function buildZoneMarkAreas(zones, dateSet) {
  const areas = [];
  (zones || []).forEach((z) => {
    const color = ZONE_FILL_COLORS[z.level];
    if (!color) return;
    if (dateSet && (!dateSet.has(z.start_date) || !dateSet.has(z.end_date))) return;
    areas.push([
      { xAxis: z.start_date, itemStyle: { color } },
      { xAxis: z.end_date },
    ]);
  });
  return areas;
}

function renderZoneEpisodesTable(tbodyId, episodes) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  const rows = (episodes || []).slice().reverse();
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="color:var(--text-muted);text-align:center;padding:16px;">该周期与阈值下未出现顶部或底部区间</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map((ep) => {
    const tone = ep.peak_level.toLowerCase().replace('_', '-');
    const ongoingTag = ep.ongoing ? ' <span class="mini-tag" style="color:#38bdf8;">进行中</span>' : '';
    const extLabel = ep.direction === 'BOTTOM' ? `最低 ${ep.extreme_score}°` : `最高 ${ep.extreme_score}°`;
    return `
      <tr>
        <td style="white-space:nowrap;">${ep.start_date} ~ ${ep.end_date}${ongoingTag}</td>
        <td>${ep.days} 天</td>
        <td><span class="badge ${toneClass(tone)}">${levelLabel(ep.peak_level)}</span></td>
        <td style="color:${scoreColor(ep.extreme_score)};font-weight:700;">${extLabel}</td>
        <td style="white-space:nowrap;">${fmtNum(ep.min_close, 2)} ~ ${fmtNum(ep.max_close, 2)}</td>
        <td class="${ep.fwd_60d_from_entry !== null ? (ep.fwd_60d_from_entry >= 0 ? 'up' : 'down') : ''}">${fmtPct(ep.fwd_60d_from_entry)}</td>
        <td class="${ep.fwd_60d_from_exit !== null ? (ep.fwd_60d_from_exit >= 0 ? 'up' : 'down') : ''}">${fmtPct(ep.fwd_60d_from_exit)}</td>
      </tr>
    `;
  }).join('');
}

function renderFactorPanel(idx) {
  document.getElementById('factorPanelTitle').textContent = `${idx.name} · 五维因子诊断`;
  const b = document.getElementById('selectedBadge');
  b.textContent = `${idx.level_label} (${fmtNum(idx.score, 1)}°)`;
  b.className = `badge ${toneClass(idx.tone)}`;

  const f = idx.factors || {};
  const w = idx.effective_weights || {};
  const m = idx.metrics || {};

  let valMeta = '该指数暂无历史PE序列，已自动重分配其余四维权重';
  if (m.pe_ttm !== null && m.pe_ttm !== undefined) {
    const erpRank = m.erp_pct_10y !== null && m.erp_pct_10y !== undefined
      ? `（高于近10年 ${fmtNum(m.erp_pct_10y, 0, '%')} 时间，ERP越高越便宜）`
      : '（ERP越高越便宜）';
    valMeta = `PE=${fmtNum(m.pe_ttm, 2)} · ERP=${fmtNum(m.erp, 2, '%')}${erpRank}`;
  }

  const defs = [
    {
      key: 'trend_ma',
      name: '1. 趋势与均线乖离',
      meta: `年线乖离 ${fmtPct(m.bias250)} · 半年线乖离 ${fmtPct(m.bias120)}`,
    },
    {
      key: 'momentum',
      name: '2. 动量超买超卖',
      meta: `RSI(14) = ${fmtNum(m.rsi14, 1)} · MACD柱 = ${fmtNum(m.macd_hist, 2)}`,
    },
    {
      key: 'volume_heat',
      name: '3. 量能拥挤与情绪',
      meta: `近1年量能分位 ${fmtNum(m.vol_pct_250, 0, '%')} · 5/60量比 ${fmtNum(m.vol_ratio, 2)}`,
    },
    {
      key: 'drawdown_pos',
      name: '4. 3年回撤与区间位置',
      meta: `相对3年高点回撤 ${fmtPct(m.drawdown_3y)}`,
    },
    {
      key: 'valuation_erp',
      name: '5. 估值与股债性价比(ERP)',
      meta: valMeta,
    },
  ];

  const list = document.getElementById('factorList');
  list.innerHTML = '';
  defs.forEach((d) => {
    const val = f[d.key];
    const effW = w[d.key];
    const hasVal = val !== null && val !== undefined;
    const width = hasVal ? Math.max(2, Math.min(100, Number(val))) : 0;
    const color = hasVal ? scoreColor(Number(val)) : '#475569';
    const wTag = effW !== undefined ? `<span class="weight-pill">${effW > 0 ? `权重 ${effW}%` : '未计入'}</span>` : '';
    const rightText = hasVal ? `${Number(val).toFixed(1)}° · ${heatWord(Number(val))}` : '未计入';
    const item = document.createElement('div');
    item.className = 'factor-item';
    item.innerHTML = `
      <div class="factor-head">
        <span>${d.name}${wTag}</span>
        <span style="color:${color};font-size:12px;">${rightText}</span>
      </div>
      <div class="factor-bar-bg">
        <div class="factor-bar-fill" style="width:${width}%;background:${color};"></div>
      </div>
      <div class="factor-meta">${d.meta}</div>
    `;
    list.appendChild(item);
  });

  document.getElementById('selectedSummary').textContent = idx.summary || '';
  const tagsBox = document.getElementById('selectedTags');
  tagsBox.innerHTML = (idx.tags || []).map((t) => `<span class="mini-tag">${t}</span>`).join('');
}

function renderLiveCalculation(code) {
  const box = document.getElementById('liveCalcBox');
  const titleEl = document.getElementById('liveCalcTitle');
  if (!box || !state.overview?.indices) return;
  const idx = state.overview.indices.find((i) => i.code === code) || state.overview.indices[0];
  if (!idx) return;

  if (titleEl) {
    titleEl.textContent = `二、实时算账示例：${idx.name} (${idx.code}) · ${idx.trade_date}`;
  }
  const f = idx.factors || {};
  const w = idx.effective_weights || {};
  const items = [
    { key: 'trend_ma', label: '趋势乖离' },
    { key: 'momentum', label: '动量超买超卖' },
    { key: 'volume_heat', label: '量能拥挤' },
    { key: 'drawdown_pos', label: '3年回撤位置' },
    { key: 'valuation_erp', label: '估值/ERP' },
  ];

  let rawSum = 0;
  const termsHtml = items.map((it) => {
    const val = f[it.key];
    const effW = Number(w[it.key] || 0);
    if (val === null || val === undefined || effW <= 0) {
      return `<div class="calc-term" style="opacity:0.65;"><strong>${it.label}</strong>：未计入（权重自动分配给其余有效因子）</div>`;
    }
    const contrib = (Number(val) * effW) / 100.0;
    rawSum += contrib;
    return `<div class="calc-term"><strong>${it.label}</strong>：<span style="color:${scoreColor(Number(val))};font-weight:700;">${Number(val).toFixed(1)}°</span> × ${effW}% = <b>${contrib.toFixed(2)}°</b></div>`;
  }).join('');

  box.innerHTML = `
    <div>当前收盘 <strong>${fmtNum(idx.close, 2)}</strong>（${fmtPct(idx.pct_change)}），五维因子按实际生效权重加权：</div>
    <div class="calc-terms">${termsHtml}</div>
    <div>
      当日原始加权温度 ≈ <strong>${rawSum.toFixed(1)}°</strong> → 经 <strong>3日 EMA 平滑</strong> 后最终过热温度 =
      <strong style="font-size:16px;color:${scoreColor(idx.score)};">${fmtNum(idx.score, 1)}°</strong>
      <span class="badge ${toneClass(idx.tone)}" style="margin-left:6px;">${idx.level_label}</span>
    </div>
  `;
}

function renderMainChart(detail) {
  const dom = document.getElementById('mainChart');
  if (typeof echarts === 'undefined') {
    dom.innerHTML = '<div style="padding:20px;color:#94a3b8;">未加载 ECharts CDN（离线模式），请检查网络后刷新。</div>';
    return;
  }
  if (!state.mainChart) {
    state.mainChart = echarts.init(dom);
    window.addEventListener('resize', () => state.mainChart && state.mainChart.resize());
  }

  const dates = detail.series.map((r) => r.date);
  const closes = detail.series.map((r) => r.close);
  const ma250 = detail.series.map((r) => r.ma250);
  const scores = detail.series.map((r) => r.score);
  const levelByDate = {};
  detail.series.forEach((r) => { levelByDate[r.date] = r.level; });
  const cfg = detail.strategy || {};
  const zoneAreas = buildZoneMarkAreas(detail.zones || []);

  const option = {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'cross' },
      backgroundColor: 'rgba(15, 23, 42, 0.96)',
      borderColor: '#334155',
      textStyle: { color: '#f1f5f9', fontSize: 12 },
      formatter(params) {
        if (!params || !params.length) return '';
        const d = params[0].axisValue;
        const lv = levelByDate[d] || 'NEUTRAL';
        const lines = [`<div style="font-weight:700;margin-bottom:4px;">${d} · ${levelLabel(lv)}</div>`];
        params.forEach((p) => {
          const val = p.value === null || p.value === undefined ? '--' : p.seriesName.includes('温度') ? `${p.value}°` : p.value;
          lines.push(`<div>${p.marker}${p.seriesName}：<b>${val}</b></div>`);
        });
        return lines.join('');
      },
    },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    legend: {
      top: 0,
      textStyle: { color: '#94a3b8', fontSize: 12 },
      data: ['收盘点位', '年线 MA250', '过热温度(0°-100°)'],
    },
    grid: [
      { left: 58, right: 24, top: 34, height: '50%' },
      { left: 58, right: 24, top: '65%', height: '24%' },
    ],
    xAxis: [
      { type: 'category', data: dates, gridIndex: 0, axisLine: { lineStyle: { color: '#334155' } }, axisLabel: { show: false } },
      { type: 'category', data: dates, gridIndex: 1, axisLine: { lineStyle: { color: '#334155' } }, axisLabel: { color: '#94a3b8', fontSize: 11 } },
    ],
    yAxis: [
      { type: 'value', scale: true, gridIndex: 0, splitLine: { lineStyle: { color: '#1e293b' } }, axisLabel: { color: '#94a3b8' } },
      { type: 'value', min: 0, max: 100, gridIndex: 1, splitLine: { lineStyle: { color: '#1e293b' } }, axisLabel: { color: '#94a3b8', formatter: '{value}°' } },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1], start: 0, end: 100 },
      { type: 'slider', xAxisIndex: [0, 1], bottom: 2, height: 18, borderColor: '#334155', textStyle: { color: '#94a3b8' } },
    ],
    series: [
      {
        name: '收盘点位',
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: closes,
        showSymbol: false,
        lineStyle: { width: 2.1, color: '#38bdf8' },
        markArea: {
          silent: true,
          data: zoneAreas,
        },
      },
      {
        name: '年线 MA250',
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: ma250,
        showSymbol: false,
        lineStyle: { width: 1.4, type: 'dashed', color: '#94a3b8' },
      },
      {
        name: '过热温度(0°-100°)',
        type: 'line',
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: scores,
        showSymbol: false,
        lineStyle: { width: 2, color: '#a78bfa' },
        areaStyle: { color: 'rgba(167, 139, 250, 0.12)' },
        markArea: {
          silent: true,
          data: zoneAreas,
        },
        markLine: {
          silent: true,
          symbol: 'none',
          label: { fontSize: 10, color: '#cbd5e1', formatter: '{b} {c}°' },
          data: [
            { yAxis: cfg.top_extreme ?? 80, lineStyle: { color: '#ef4444', type: 'dashed' }, name: '极度顶' },
            { yAxis: cfg.top_watch ?? 68, lineStyle: { color: '#f59e0b', type: 'dotted' }, name: '警戒顶' },
            { yAxis: cfg.bottom_watch ?? 32, lineStyle: { color: '#22d3ee', type: 'dotted' }, name: '关注底' },
            { yAxis: cfg.bottom_extreme ?? 20, lineStyle: { color: '#00e676', type: 'dashed' }, name: '极度底' },
          ],
        },
      },
    ],
  };
  state.mainChart.setOption(option, true);
}

/* ---------- Backtest ---------- */
function readStrategyForm() {
  return {
    bottom_extreme: Number(document.getElementById('pBottomExt').value || 20),
    bottom_watch: Number(document.getElementById('pBottomWatch').value || 32),
    top_watch: Number(document.getElementById('pTopWatch').value || 68),
    top_extreme: Number(document.getElementById('pTopExt').value || 80),
    weights: {
      trend_ma: Number(document.getElementById('wTrend').value || 0.25),
      momentum: Number(document.getElementById('wMomentum').value || 0.20),
      volume_heat: Number(document.getElementById('wVolume').value || 0.20),
      drawdown_pos: Number(document.getElementById('wDrawdown').value || 0.15),
      valuation_erp: Number(document.getElementById('wValuation').value || 0.20),
    },
  };
}

async function runBacktestUI() {
  const code = document.getElementById('btIndex').value || state.selectedCode || 'sh000300';
  const years = Number(document.getElementById('btYears').value || 5);
  const strategy = readStrategyForm();
  const btn = document.getElementById('btnRunBacktest');
  btn.disabled = true;
  btn.textContent = '回测计算中...';

  try {
    const res = await apiFetch('/api/backtest', {
      method: 'POST',
      body: JSON.stringify({ code, years, strategy }),
    });
    state.btLoaded = true;
    renderBacktestResults(res);
  } catch (err) {
    showToast(`回测失败：${err.message}`, 4500);
  } finally {
    btn.disabled = false;
    btn.textContent = '运行回测';
  }
}

function renderBacktestResults(bt) {
  const sm = bt.strategy_metrics;
  const bm = bt.benchmark_metrics;
  const kpiBox = document.getElementById('btKpis');
  kpiBox.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">择时策略累计收益</div>
      <div class="kpi-val ${sm.total_return_pct >= 0 ? 'up' : 'down'}">${fmtPct(sm.total_return_pct)}</div>
      <div class="kpi-sub">基准买入持有：${fmtPct(bm.total_return_pct)}（年化 ${fmtPct(sm.cagr_pct)} vs ${fmtPct(bm.cagr_pct)}）</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">策略最大回撤</div>
      <div class="kpi-val" style="color:#38bdf8">${fmtPct(sm.max_drawdown_pct)}</div>
      <div class="kpi-sub">基准最大回撤：${fmtPct(bm.max_drawdown_pct)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">策略夏普比率</div>
      <div class="kpi-val">${fmtNum(sm.sharpe, 2)}</div>
      <div class="kpi-sub">基准夏普：${fmtNum(bm.sharpe, 2)} · 调仓次数：${bt.trade_count}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">回测区间与样本</div>
      <div class="kpi-val" style="font-size:16px;padding-top:4px;">${bt.start_date} ~ ${bt.end_date}</div>
      <div class="kpi-sub">共 ${bt.trading_days} 个交易日</div>
    </div>
  `;

  // Forward win-rate table
  const rowsDef = [
    { key: 'bottom_extreme', label: '极度底部 (黄金坑)', tone: 'bottom-extreme' },
    { key: 'bottom_watch', label: '底部关注 (含极度底)', tone: 'bottom-watch' },
    { key: 'top_watch', label: '顶部警戒 (含极度顶)', tone: 'top-watch' },
    { key: 'top_extreme', label: '极度顶部 (泡沫顶)', tone: 'top-extreme' },
  ];
  const statsBody = document.getElementById('btStatsBody');
  statsBody.innerHTML = rowsDef.map((rd) => {
    const s = bt.signals[rd.key];
    const fmtH = (hKey) => {
      const h = s.horizons[hKey];
      if (!h || !h.samples) return '--';
      return `<strong>${h.win_rate}%</strong> / ${fmtPct(h.avg_return)}`;
    };
    return `
      <tr>
        <td><span class="badge ${toneClass(rd.tone)}">${rd.label}</span></td>
        <td>${s.count} 次</td>
        <td>${fmtH('20d')}</td>
        <td>${fmtH('60d')}</td>
        <td>${fmtH('120d')}</td>
      </tr>
    `;
  }).join('');

  // Zone episodes table in Backtest tab
  renderZoneEpisodesTable('btEventsBody', bt.zone_episodes || []);

  // Equity curve chart with subtle top/bottom zone background bands
  const dom = document.getElementById('btEquityChart');
  if (typeof echarts === 'undefined') return;
  if (!state.btEquityChart) {
    state.btEquityChart = echarts.init(dom);
    window.addEventListener('resize', () => state.btEquityChart && state.btEquityChart.resize());
  }
  const dates = bt.curve.map((c) => c.date);
  const dateSet = new Set(dates);
  const btZoneAreas = buildZoneMarkAreas(bt.zones || [], dateSet);
  state.btEquityChart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: 'rgba(15, 23, 42, 0.94)',
      borderColor: '#334155',
      textStyle: { color: '#f1f5f9', fontSize: 12 },
    },
    legend: { top: 0, textStyle: { color: '#94a3b8' }, data: ['顶底择时策略净值', '指数买入持有净值', '动态仓位(%)'] },
    grid: { left: 50, right: 48, top: 34, bottom: 26 },
    xAxis: { type: 'category', data: dates, axisLabel: { color: '#94a3b8', fontSize: 11 } },
    yAxis: [
      { type: 'value', scale: true, splitLine: { lineStyle: { color: '#1e293b' } }, axisLabel: { color: '#94a3b8' } },
      { type: 'value', min: 0, max: 100, splitLine: { show: false }, axisLabel: { color: '#64748b', formatter: '{value}%' } },
    ],
    series: [
      {
        name: '顶底择时策略净值',
        type: 'line',
        data: bt.curve.map((c) => c.strategy_nav),
        showSymbol: false,
        lineStyle: { width: 2.2, color: '#10b981' },
        markArea: { silent: true, data: btZoneAreas },
      },
      { name: '指数买入持有净值', type: 'line', data: bt.curve.map((c) => c.benchmark_nav), showSymbol: false, lineStyle: { width: 1.8, color: '#94a3b8', type: 'dashed' } },
      { name: '动态仓位(%)', type: 'line', yAxisIndex: 1, step: 'end', data: bt.curve.map((c) => c.exposure_pct), showSymbol: false, lineStyle: { width: 1, color: 'rgba(56,189,248,0.45)' }, areaStyle: { color: 'rgba(56,189,248,0.08)' } },
    ],
  }, true);
}

/* ---------- Config & Alerts ---------- */
async function loadConfig() {
  try {
    const cfg = await apiFetch('/api/config');
    state.config = cfg;

    // Strategy form
    const s = cfg.strategy || {};
    document.getElementById('pBottomExt').value = s.bottom_extreme ?? 20;
    document.getElementById('pBottomWatch').value = s.bottom_watch ?? 32;
    document.getElementById('pTopWatch').value = s.top_watch ?? 68;
    document.getElementById('pTopExt').value = s.top_extreme ?? 80;
    const w = s.weights || {};
    document.getElementById('wTrend').value = w.trend_ma ?? 0.25;
    document.getElementById('wMomentum').value = w.momentum ?? 0.20;
    document.getElementById('wVolume').value = w.volume_heat ?? 0.20;
    document.getElementById('wDrawdown').value = w.drawdown_pos ?? 0.15;
    document.getElementById('wValuation').value = w.valuation_erp ?? 0.20;

    // Scheduler
    const sch = cfg.scheduler || {};
    document.getElementById('schEnabled').checked = !!sch.enabled;
    document.getElementById('schTradingOnly').checked = sch.trading_hours_only !== false;
    document.getElementById('schNotifyWatch').checked = !!sch.notify_watch_level;
    document.getElementById('schInterval').value = sch.interval_minutes ?? 30;
    document.getElementById('schCooldown').value = sch.cooldown_hours ?? 12;

    // Notifications
    const n = cfg.notifications || {};
    document.getElementById('wecomEnabled').checked = !!n.wecom?.enabled;
    document.getElementById('wecomUrl').value = n.wecom?.webhook_url || '';

    document.getElementById('dingEnabled').checked = !!n.dingtalk?.enabled;
    document.getElementById('dingUrl').value = n.dingtalk?.webhook_url || '';
    document.getElementById('dingSecret').value = n.dingtalk?.secret || '';

    document.getElementById('feishuEnabled').checked = !!n.feishu?.enabled;
    document.getElementById('feishuUrl').value = n.feishu?.webhook_url || '';
    document.getElementById('feishuSecret').value = n.feishu?.secret || '';

    document.getElementById('emailEnabled').checked = !!n.email?.enabled;
    document.getElementById('emailHost').value = n.email?.smtp_host || 'smtp.gmail.com';
    document.getElementById('emailPort').value = n.email?.smtp_port ?? 465;
    document.getElementById('emailSsl').checked = n.email?.use_ssl !== false;
    document.getElementById('emailUser').value = n.email?.username || '';
    document.getElementById('emailPass').value = n.email?.password || '';
    document.getElementById('emailSender').value = n.email?.sender || '';
    document.getElementById('emailRecipients').value = (n.email?.recipients || []).join(', ');
  } catch (err) {
    showToast(`读取配置失败：${err.message}`);
  }
}

function readNotificationConfig() {
  const recStr = document.getElementById('emailRecipients').value || '';
  return {
    scheduler: {
      enabled: document.getElementById('schEnabled').checked,
      trading_hours_only: document.getElementById('schTradingOnly').checked,
      notify_watch_level: document.getElementById('schNotifyWatch').checked,
      interval_minutes: Number(document.getElementById('schInterval').value || 30),
      cooldown_hours: Number(document.getElementById('schCooldown').value || 12),
    },
    notifications: {
      wecom: {
        enabled: document.getElementById('wecomEnabled').checked,
        webhook_url: document.getElementById('wecomUrl').value.trim(),
      },
      dingtalk: {
        enabled: document.getElementById('dingEnabled').checked,
        webhook_url: document.getElementById('dingUrl').value.trim(),
        secret: document.getElementById('dingSecret').value.trim(),
      },
      feishu: {
        enabled: document.getElementById('feishuEnabled').checked,
        webhook_url: document.getElementById('feishuUrl').value.trim(),
        secret: document.getElementById('feishuSecret').value.trim(),
      },
      email: {
        enabled: document.getElementById('emailEnabled').checked,
        smtp_host: document.getElementById('emailHost').value.trim(),
        smtp_port: Number(document.getElementById('emailPort').value || 465),
        use_ssl: document.getElementById('emailSsl').checked,
        username: document.getElementById('emailUser').value.trim(),
        password: document.getElementById('emailPass').value,
        sender: document.getElementById('emailSender').value.trim(),
        recipients: recStr.split(',').map((s) => s.trim()).filter(Boolean),
      },
    },
  };
}

async function loadAlerts() {
  const dir = document.getElementById('alertFilterDir').value;
  try {
    const res = await apiFetch(`/api/alerts?limit=100${dir ? `&direction=${dir}` : ''}`);
    const tbody = document.getElementById('alertsTableBody');
    if (!res.alerts || res.alerts.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:18px;">暂无历史预警记录。点击顶部「立即检测预警」或等待市场进入底部/顶部区间。</td></tr>';
      return;
    }
    tbody.innerHTML = res.alerts.map((a) => {
      const tone = a.level.toLowerCase().replace('_', '-');
      const chanEntries = Object.entries(a.channels || {});
      const chanHtml = chanEntries.length
        ? chanEntries.map(([k, v]) => `<span class="mini-tag" style="color:${v.ok ? '#34d399' : '#f87171'}">${k}:${v.ok ? '成功' : '失败'}</span>`).join(' ')
        : '<span class="mini-tag">仅看板记录</span>';
      return `
        <tr>
          <td style="white-space:nowrap;">${a.created_at}</td>
          <td style="white-space:nowrap;">${a.trade_date}</td>
          <td><strong>${a.index_name}</strong><br><span class="index-code">${a.index_code}</span></td>
          <td><span class="badge ${toneClass(tone)}">${levelLabel(a.level)}</span></td>
          <td style="color:${scoreColor(a.score)};font-weight:700;">${fmtNum(a.score, 1)}°</td>
          <td style="white-space:nowrap;">${fmtNum(a.close_price, 2)}<br><small class="${a.pct_change >= 0 ? 'up' : 'down'}">${fmtPct(a.pct_change)}</small></td>
          <td>${(a.tags || []).map((t) => `<span class="mini-tag">${t}</span>`).join(' ')}<div style="font-size:12px;color:var(--text-secondary);margin-top:3px;">${a.summary}</div></td>
          <td>${chanHtml}</td>
        </tr>
      `;
    }).join('');
  } catch (err) {
    showToast(`加载预警历史失败：${err.message}`);
  }
}

/* ---------- Events Binding ---------- */
function initBindings() {
  document.getElementById('btnRefresh').addEventListener('click', () => loadOverview(true));

  document.getElementById('btnScanAlert').addEventListener('click', async () => {
    const btn = document.getElementById('btnScanAlert');
    btn.disabled = true;
    try {
      const res = await apiFetch('/api/alerts/scan', { method: 'POST', body: JSON.stringify({ force: true }) });
      if (res.triggered_count > 0) {
        showToast(`检测到 ${res.triggered_count} 条顶底预警并已写入历史记录！`, 4500);
      } else {
        showToast('扫描完成：当前 5 大核心宽基均处于中性区间或处于防刷屏冷却期内。', 4000);
      }
      loadAlerts();
    } catch (err) {
      showToast(`预警扫描失败：${err.message}`, 4500);
    } finally {
      btn.disabled = false;
    }
  });

  document.querySelectorAll('.range-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.chartYears = Number(btn.dataset.years || 5);
      document.querySelectorAll('.range-btn').forEach((b) => b.classList.toggle('btn-primary', b === btn));
      selectIndex(state.selectedCode);
    });
  });

  document.getElementById('btnJumpLogic')?.addEventListener('click', () => {
    switchTab('methodology');
  });

  document.getElementById('logicIndexSelect')?.addEventListener('change', (e) => {
    renderLiveCalculation(e.target.value);
  });

  document.getElementById('btnRunBacktest').addEventListener('click', runBacktestUI);

  document.getElementById('btnSaveStrategy').addEventListener('click', async () => {
    try {
      await apiFetch('/api/config', {
        method: 'POST',
        body: JSON.stringify({ strategy: readStrategyForm() }),
      });
      showToast('策略参数已保存，正在用新参数刷新监控总览...');
      await loadOverview(false);
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById('btnSendDailyReport')?.addEventListener('click', async () => {
    const btn = document.getElementById('btnSendDailyReport');
    btn.disabled = true;
    btn.textContent = '生成并推送日报中...';
    try {
      await apiFetch('/api/config', {
        method: 'POST',
        body: JSON.stringify(readNotificationConfig()),
      });
      const res = await apiFetch('/api/report/daily', {
        method: 'POST',
        body: JSON.stringify({ force_refresh: false, channels: ['feishu', 'email'] }),
      });
      const summary = Object.entries(res.channels || {})
        .map(([k, v]) => `${k}: ${v.ok ? '成功' : (v.skipped ? '未启用' : v.detail)}`)
        .join(' | ');
      showToast(`今日日报推送完成（${res.trade_date}）：${summary}`, 6000);
    } catch (err) {
      showToast(`日报推送失败：${err.message}`, 5000);
    } finally {
      btn.disabled = false;
      btn.textContent = '立即推送今日日报（飞书+邮件）';
    }
  });

  document.getElementById('btnSaveNotif').addEventListener('click', async () => {
    try {
      await apiFetch('/api/config', {
        method: 'POST',
        body: JSON.stringify(readNotificationConfig()),
      });
      showToast('通知渠道与定时监控配置已保存！');
    } catch (err) {
      showToast(`保存配置失败：${err.message}`);
    }
  });

  document.querySelectorAll('.test-chan-btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const channel = btn.dataset.channel;
      btn.disabled = true;
      try {
        // Save current form first so test uses latest inputs
        await apiFetch('/api/config', {
          method: 'POST',
          body: JSON.stringify(readNotificationConfig()),
        });
        const res = await apiFetch('/api/notifications/test', {
          method: 'POST',
          body: JSON.stringify({ channel }),
        });
        const r = res.result?.[channel];
        if (r?.ok) {
          showToast(`[${channel}] 测试推送成功：${r.detail}`, 4500);
        } else {
          showToast(`[${channel}] 测试失败：${r?.detail || '未知错误'}`, 5500);
        }
      } catch (err) {
        showToast(`测试请求失败：${err.message}`, 4500);
      } finally {
        btn.disabled = false;
      }
    });
  });

  document.getElementById('alertFilterDir').addEventListener('change', loadAlerts);
  document.getElementById('btnReloadAlerts').addEventListener('click', loadAlerts);
  document.getElementById('btnClearAlerts').addEventListener('click', async () => {
    if (!confirm('确认清空全部本地历史预警记录吗？')) return;
    await apiFetch('/api/alerts', { method: 'DELETE' });
    showToast('已清空历史预警记录');
    loadAlerts();
  });
}

window.addEventListener('DOMContentLoaded', async () => {
  initTabs();
  initBindings();
  await loadConfig();
  await loadOverview(false);
});
