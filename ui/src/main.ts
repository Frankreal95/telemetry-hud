import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

type PricingRow = { input: number; cache_read: number; output: number };
type PricingMap = Record<string, PricingRow>;
type Lang = 'en' | 'zh';

interface OverviewData {
  days: number;
  model_filter: string;
  available_models: string[];
  kpis: {
    cache_hit_rate: number;
    total_input_tokens: number;
    total_cache_read_tokens: number;
    total_output_tokens: number;
    actual_cost: number;
    cache_savings: number;
    tool_call_count: number;
    execution_success_rate: number;
    error_count: number;
    background_task_count?: number;
    nonzero_exit_count?: number;
    cache_drop_count?: number;
    conversation_count: number;
  };
  cache_diagnostics?: {
    warm_hit_rate: number;
    causes: Array<{
      key: string;
      label: string;
      calls: number;
      input_tokens: number;
      cache_read_tokens: number;
      cache_hit_rate: number;
      uncached_share: number;
    }>;
  };
  daily_series: Array<{
    date: string;
    input_tokens: number;
    cache_read_tokens: number;
    output_tokens: number;
    cache_hit_rate: number;
    cost: number;
    calls: number;
  }>;
  model_breakdown: Array<{
    model: string;
    calls: number;
    input_tokens: number;
    cache_read_tokens: number;
    output_tokens: number;
    cache_hit_rate: number;
    actual_cost: number;
    cache_savings: number;
  }>;
  tool_stats: Array<{ name: string; calls: number; errors: number; nonzero_exits?: number }>;
  skill_subagent_stats: {
    subagent_calls: number;
    skills: Array<{ name: string; activations: number }>;
  };
  conversations: Array<{
    conversation_id: string;
    title: string;
    primary_model: string;
    updated_at: string;
    step_count: number;
    input_tokens: number;
    cache_read_tokens: number;
    output_tokens: number;
    cache_hit_rate: number;
    actual_cost: number;
    cache_savings: number;
    cache_drop_count: number;
    tool_call_count: number;
    error_count: number;
  }>;
}

interface StepDetail {
  step_index: number;
  planner_turn: number;
  model: string;
  prev_model?: string;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  total_input: number;
  cache_hit_rate: number;
  cache_drop: boolean;
  cache_drop_reason?: string;
  turn_bucket?: string;
  idle_gap_sec?: number;
  actual_cost: number;
  cache_savings: number;
  tools: string[];
  tool_errors?: number;
  status: string;
  created_at: string;
  duration_sec: number;
}

interface ConversationDetail {
  conversation_id?: string;
  title?: string;
  primary_model?: string;
  cache_hit_rate?: number;
  actual_cost?: number;
  cache_savings?: number;
  error?: string;
  steps: StepDetail[];
}

const state: {
  lang: Lang;
  tab: 'overview' | 'detail' | 'pricing';
  days: number;
  modelFilter: string;
  overview: OverviewData | null;
  selectedConvId: string | null;
  detail: ConversationDetail | null;
  pricing: PricingMap;
  defaultPricing: PricingMap;
  loading: boolean;
  banner: string;
} = {
  lang: 'en',
  tab: 'overview',
  days: 14,
  modelFilter: 'all',
  overview: null,
  selectedConvId: null,
  detail: null,
  pricing: {},
  defaultPricing: {},
  loading: false,
  banner: '',
};

const app = new App({ name: 'Telemetry HUD', version: '0.2.0' }, {});

function t(en: string, zh: string): string {
  return state.lang === 'zh' ? zh : en;
}

function esc(str: unknown): string {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

function fmtPct(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

function fmtUsd(v: number): string {
  if (v > 0 && v < 0.0001) return '<$0.0001';
  return `$${v.toFixed(4)}`;
}

function hitTagClass(rate: number): string {
  if (rate >= 0.7) return 'tag-good';
  if (rate >= 0.4) return 'tag-warn';
  return 'tag-bad';
}

function dropReasonBadge(s: StepDetail): string {
  if (!s.cache_drop) return '';
  if (s.cache_drop_reason === 'model_switch') {
    const tip = s.prev_model
      ? `${s.prev_model} → ${s.model}`
      : t('In-session model switch isolates KV cache', '同会话切换模型导致缓存隔离');
    return `<span class="tag tag-warn" title="${esc(tip)}">${t('Model Switch', '切模型')}</span>`;
  }
  if (s.cache_drop_reason === 'ttl_expired') {
    const mins = s.idle_gap_sec ? `${Math.round(s.idle_gap_sec / 60)}m` : '>5m';
    const tip = t(
      `Cache TTL expired after ${mins} idle gap`,
      `停顿 ${mins} 后缓存 TTL 过期重热`
    );
    return `<span class="tag tag-bad" title="${esc(tip)}">${t('TTL Expired', '超时过期')}</span>`;
  }
  if (s.cache_drop_reason === 'context_spike') {
    return `<span class="tag tag-bad" title="${t('Large new input (>15K tokens) in a single turn', '单轮注入大段新上下文 (>15K)')}">${t('Context Spike', '大输入')}</span>`;
  }
  return `<span class="tag tag-bad" title="${t('Noticeable cache hit drop', '缓存命中率明显回落')}">${t('Drop', '回落')}</span>`;
}

function dropReasonText(s: StepDetail): string {
  if (!s.cache_drop) return '';
  if (s.cache_drop_reason === 'model_switch') {
    return ` ⚠️ ${t('Model Switch', '切模型')} (${s.prev_model || '?'} → ${s.model})`;
  }
  if (s.cache_drop_reason === 'ttl_expired') {
    const mins = s.idle_gap_sec ? `${Math.round(s.idle_gap_sec / 60)}m` : '>5m';
    return ` ⚠️ ${t('TTL Expired', '超时过期')} (${mins})`;
  }
  if (s.cache_drop_reason === 'context_spike') return ` ⚠️ ${t('Context Spike', '大输入')}`;
  return ` ⚠️ ${t('Cache Drop', '缓存回落')}`;
}

function setBanner(msg: string) {
  state.banner = msg;
  render();
  if (msg) {
    setTimeout(() => {
      if (state.banner === msg) {
        state.banner = '';
        render();
      }
    }, 3500);
  }
}

async function refreshOverview() {
  state.loading = true;
  render();
  try {
    const res = await app.callServerTool({
      name: 'get_overview',
      arguments: { days: state.days, model_filter: state.modelFilter },
    });
    if (res.structuredContent) {
      state.overview = res.structuredContent as unknown as OverviewData;
      if (!state.selectedConvId && state.overview.conversations.length > 0) {
        state.selectedConvId = state.overview.conversations[0].conversation_id;
      }
    }
  } catch (err) {
    setBanner(`${t('Refresh failed', '刷新失败')}: ${err instanceof Error ? err.message : String(err)}`);
  } finally {
    state.loading = false;
    render();
  }
}

async function selectConversation(convId: string) {
  state.selectedConvId = convId;
  state.tab = 'detail';
  state.loading = true;
  render();
  try {
    const res = await app.callServerTool({
      name: 'get_conversation_detail',
      arguments: { conversation_id: convId },
    });
    if (res.structuredContent) {
      state.detail = res.structuredContent as unknown as ConversationDetail;
    }
  } catch (err) {
    setBanner(`${t('Failed to load session detail', '加载会话明细失败')}: ${err instanceof Error ? err.message : String(err)}`);
  } finally {
    state.loading = false;
    render();
  }
}

async function loadPricingState() {
  try {
    const res = await app.callServerTool({ name: 'get_pricing', arguments: {} });
    const sc = res.structuredContent as { pricing?: PricingMap; defaults?: PricingMap } | undefined;
    if (sc?.pricing) state.pricing = sc.pricing;
    if (sc?.defaults) state.defaultPricing = sc.defaults;
    render();
  } catch {
    // Fallback if pricing already came from open_dashboard
  }
}

async function savePricingState(nextPricing: PricingMap) {
  state.loading = true;
  render();
  try {
    const res = await app.callServerTool({
      name: 'save_pricing',
      arguments: { pricing: nextPricing },
    });
    const sc = res.structuredContent as { pricing?: PricingMap } | undefined;
    if (sc?.pricing) state.pricing = sc.pricing;
    await refreshOverview();
    if (state.selectedConvId) {
      const detailRes = await app.callServerTool({
        name: 'get_conversation_detail',
        arguments: { conversation_id: state.selectedConvId },
      });
      if (detailRes.structuredContent) {
        state.detail = detailRes.structuredContent as unknown as ConversationDetail;
      }
    }
    setBanner(t('Pricing saved & costs recalculated', '单价配置已保存并重算成本'));
  } catch (err) {
    setBanner(`${t('Failed to save pricing', '保存单价失败')}: ${err instanceof Error ? err.message : String(err)}`);
  } finally {
    state.loading = false;
    render();
  }
}

function renderDailySvg(series: OverviewData['daily_series']): string {
  if (!series || series.length === 0) {
    return `<div class="panel-note">${t('No daily telemetry in the selected range', '当前筛选范围内暂无每日数据')}</div>`;
  }
  const w = 640;
  const h = 175;
  const padL = 36;
  const padR = 16;
  const padT = 16;
  const padB = 26;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxTok = Math.max(
    1,
    ...series.map((d) => d.input_tokens + d.cache_read_tokens + d.output_tokens)
  );
  const barW = Math.max(8, Math.min(28, plotW / series.length - 6));

  const bars = series
    .map((d, i) => {
      const cx = padL + ((i + 0.5) * plotW) / series.length;
      const total = d.input_tokens + d.cache_read_tokens + d.output_tokens;
      const barH = (total / maxTok) * plotH;
      const y = padT + plotH - barH;
      const cacheH = total > 0 ? (d.cache_read_tokens / total) * barH : 0;
      const cacheY = padT + plotH - cacheH;
      const label = d.date.slice(5);
      return `
        <rect x="${(cx - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="3" fill="var(--bg-tertiary)" />
        <rect x="${(cx - barW / 2).toFixed(1)}" y="${cacheY.toFixed(1)}" width="${barW.toFixed(1)}" height="${cacheH.toFixed(1)}" rx="3" fill="var(--accent-info)" opacity="0.55" />
        <text x="${cx.toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="10" fill="var(--text-secondary)">${esc(label)}</text>
      `;
    })
    .join('');

  const linePts = series
    .map((d, i) => {
      const cx = padL + ((i + 0.5) * plotW) / series.length;
      const cy = padT + plotH * (1 - d.cache_hit_rate);
      return `${cx.toFixed(1)},${cy.toFixed(1)}`;
    })
    .join(' ');

  const dots = series
    .map((d, i) => {
      const cx = padL + ((i + 0.5) * plotW) / series.length;
      const cy = padT + plotH * (1 - d.cache_hit_rate);
      return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.5" fill="var(--accent-success)" stroke="var(--bg-secondary)" stroke-width="1.5"><title>${esc(d.date)}: ${t('Hit Rate', '命中率')} ${fmtPct(d.cache_hit_rate)}</title></circle>`;
    })
    .join('');

  return `
    <div class="svg-wrap">
      <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet">
        <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="var(--border-secondary)" stroke-dasharray="3 3"/>
        <line x1="${padL}" y1="${padT + plotH / 2}" x2="${w - padR}" y2="${padT + plotH / 2}" stroke="var(--border-secondary)" stroke-dasharray="3 3"/>
        <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="var(--border-primary)"/>
        <text x="${padL - 5}" y="${padT + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">100%</text>
        <text x="${padL - 5}" y="${padT + plotH / 2 + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">50%</text>
        <text x="${padL - 5}" y="${padT + plotH + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">0%</text>
        ${bars}
        <polyline fill="none" stroke="var(--accent-success)" stroke-width="2" points="${linePts}" />
        ${dots}
      </svg>
    </div>
  `;
}

function renderStepSvg(steps: StepDetail[]): string {
  if (!steps || steps.length === 0) {
    return `<div class="panel-note">${t('No step telemetry available', '暂无步骤数据')}</div>`;
  }
  const w = 640;
  const h = 175;
  const padL = 36;
  const padR = 16;
  const padT = 18;
  const padB = 26;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxCtx = Math.max(1, ...steps.map((s) => s.total_input));

  const xAt = (i: number) =>
    steps.length === 1 ? padL + plotW / 2 : padL + (i / (steps.length - 1)) * plotW;

  const ctxArea = [
    `${xAt(0).toFixed(1)},${padT + plotH}`,
    ...steps.map((s, i) => `${xAt(i).toFixed(1)},${(padT + plotH * (1 - s.total_input / maxCtx)).toFixed(1)}`),
    `${xAt(steps.length - 1).toFixed(1)},${padT + plotH}`,
  ].join(' ');

  const hitLine = steps
    .map((s, i) => `${xAt(i).toFixed(1)},${(padT + plotH * (1 - s.cache_hit_rate)).toFixed(1)}`)
    .join(' ');

  const markers = steps
    .map((s, i) => {
      const cx = xAt(i);
      const cy = padT + plotH * (1 - s.cache_hit_rate);
      const color = s.cache_drop ? 'var(--accent-danger)' : 'var(--accent-success)';
      const r = s.cache_drop ? 5 : 3.5;
      return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r}" fill="${color}" stroke="var(--bg-secondary)" stroke-width="1.5"><title>Turn ${s.planner_turn} (Step ${s.step_index}): ${t('Hit Rate', '命中率')} ${fmtPct(s.cache_hit_rate)}${dropReasonText(s)}</title></circle>`;
    })
    .join('');

  const labels = steps
    .filter((_, i) => steps.length <= 12 || i % Math.ceil(steps.length / 10) === 0 || i === steps.length - 1)
    .map((s) => {
      const idx = steps.indexOf(s);
      return `<text x="${xAt(idx).toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="10" fill="var(--text-secondary)">#${s.planner_turn}</text>`;
    })
    .join('');

  return `
    <div class="svg-wrap">
      <svg class="svg-chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet">
        <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="var(--border-secondary)" stroke-dasharray="3 3"/>
        <line x1="${padL}" y1="${padT + plotH / 2}" x2="${w - padR}" y2="${padT + plotH / 2}" stroke="var(--border-secondary)" stroke-dasharray="3 3"/>
        <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="var(--border-primary)"/>
        <text x="${padL - 5}" y="${padT + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">100%</text>
        <text x="${padL - 5}" y="${padT + plotH / 2 + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">50%</text>
        <text x="${padL - 5}" y="${padT + plotH + 4}" text-anchor="end" font-size="10" fill="var(--text-secondary)">0%</text>
        <polygon fill="var(--accent-info)" opacity="0.16" points="${ctxArea}" />
        <polyline fill="none" stroke="var(--accent-success)" stroke-width="2" points="${hitLine}" />
        ${markers}
        ${labels}
      </svg>
    </div>
  `;
}

function renderOverviewTab(ov: OverviewData): string {
  const k = ov.kpis;
  const maxToolCalls = Math.max(1, ...ov.tool_stats.map((t) => t.calls));

  const modelRows = ov.model_breakdown
    .map(
      (m) => `
      <tr>
        <td><code>${esc(m.model)}</code></td>
        <td class="num">${m.calls}</td>
        <td class="num"><span class="tag ${hitTagClass(m.cache_hit_rate)}">${fmtPct(m.cache_hit_rate)}</span></td>
        <td class="num">${fmtTokens(m.cache_read_tokens)}</td>
        <td class="num">${fmtTokens(m.input_tokens)}</td>
        <td class="num">${fmtTokens(m.output_tokens)}</td>
        <td class="num">${fmtUsd(m.actual_cost)}</td>
        <td class="num text-success">${fmtUsd(m.cache_savings)}</td>
      </tr>
    `
    )
    .join('');

  const causeLabelMap: Record<string, [string, string]> = {
    model_switch: ['In-Session Model Switch', '同会话切模型'],
    ttl_expired: ['Idle TTL Expired (>5m)', '停顿 >5m 过期'],
    warm_active: ['Warm Active (≤5m)', '连续热调用 (≤5m)'],
    first_turn: ['First-Turn Cold Base', '新会话首轮底座'],
  };

  const causeAdvice: Record<string, string> = {
    model_switch: t('Avoid switching models mid-session on long context', '长上下文避免同窗来回切模型'),
    ttl_expired: t('Run /compact or start fresh after >5m idle gaps', '超 5m 停顿后长会话先 /compact 或新开'),
    warm_active: t('Expected incremental tool outputs & new code', '正常工具返回与新增代码上下文'),
    first_turn: t('Deduplicate global skills to trim cold-start base', '去重重复 Skill 底座，减少无效冷启动'),
  };

  const causeRows = (ov.cache_diagnostics?.causes ?? [])
    .map((c) => {
      const pair = causeLabelMap[c.key];
      const label = pair ? t(pair[0], pair[1]) : c.label;
      return `
      <tr>
        <td><strong>${esc(label)}</strong></td>
        <td class="num">${c.calls}</td>
        <td class="num"><span class="tag ${hitTagClass(c.cache_hit_rate)}">${fmtPct(c.cache_hit_rate)}</span></td>
        <td class="num">${fmtTokens(c.input_tokens)}</td>
        <td class="num">${fmtPct(c.uncached_share)}</td>
        <td class="panel-note">${esc(causeAdvice[c.key] ?? '')}</td>
      </tr>
    `;
    })
    .join('');

  const toolBars = ov.tool_stats.length
    ? ov.tool_stats
        .slice(0, 10)
        .map(
          (tool) => `
        <div class="bar-row">
          <span class="bar-name" title="${esc(tool.name)}">${esc(tool.name)}</span>
          <div class="bar-track"><div class="bar-fill" style="width:${((tool.calls / maxToolCalls) * 100).toFixed(1)}%"></div></div>
          <span class="bar-meta">${tool.calls}${t('x', '次')}${tool.errors > 0 ? ` <span class="text-danger">${tool.errors} ${t('err', '错')}</span>` : ''}${(tool.nonzero_exits ?? 0) > 0 ? ` <span class="text-warning">${tool.nonzero_exits} ${t('exit!=0', '非零')}</span>` : ''}</span>
        </div>
      `
        )
        .join('')
    : `<div class="panel-note">${t('No tool calls recorded', '暂无工具调用记录')}</div>`;

  const skillPills = ov.skill_subagent_stats.skills.length
    ? ov.skill_subagent_stats.skills
        .map((s) => `<span class="tag tag-info">${esc(s.name)} ×${s.activations}</span>`)
        .join(' ')
    : `<span class="panel-note">${t('No skill activations recorded', '暂无 Skill 触发记录')}</span>`;

  const warmHitRate = ov.cache_diagnostics?.warm_hit_rate ?? k.cache_hit_rate;

  return `
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">${t('Global Cache Hit Rate', '全局缓存命中率')}</div>
        <div class="kpi-value ${k.cache_hit_rate >= 0.7 ? 'text-success' : k.cache_hit_rate >= 0.4 ? 'text-warning' : 'text-danger'}">${fmtPct(k.cache_hit_rate)}</div>
        <div class="kpi-sub">${t('Warm active', '热调用命中')} ${fmtPct(warmHitRate)} · ${k.conversation_count} ${t('sessions', '会话')}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">${t('Est. Cost / Cache Saved', '估算费用 / 缓存已省 (参考价)')}</div>
        <div class="kpi-value">${fmtUsd(k.actual_cost)}</div>
        <div class="kpi-sub text-success">${t('Saved', '缓存已省')} ${fmtUsd(k.cache_savings)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">${t('Token Breakdown', 'Token 构成')}</div>
        <div class="kpi-value">${fmtTokens(k.total_cache_read_tokens + k.total_input_tokens + k.total_output_tokens)}</div>
        <div class="kpi-sub">${t('New In', '新输入')} ${fmtTokens(k.total_input_tokens)} · ${t('Out', '输出')} ${fmtTokens(k.total_output_tokens)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">${t('Agent Success Rate', 'Agent 执行成功率')}</div>
        <div class="kpi-value ${k.execution_success_rate >= 0.95 ? 'text-success' : 'text-warning'}">${fmtPct(k.execution_success_rate)}</div>
        <div class="kpi-sub">${t('Calls', '调用')} ${k.tool_call_count} · ${t('Err', '报错')} ${k.error_count} · ${t('Exit!=0', '非零码')} ${k.nonzero_exit_count ?? 0} · ${t('BG', '后台')} ${k.background_task_count ?? 0}</div>
      </div>
    </div>

    ${
      causeRows
        ? `<div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Uncached Token Attribution (Why Cache Missed)', '未命中 Token 归因（为什么没命中缓存？）')}</h3>
        <span class="panel-note">${t('Sorted by uncached New Input share', '按未命中 New Input 占比排序')}</span>
      </div>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>${t('Bucket', '场景')}</th>
              <th class="num">${t('Turns', '步数')}</th>
              <th class="num">${t('Hit Rate', '该场景命中率')}</th>
              <th class="num">${t('New Input', '未命中新输入')}</th>
              <th class="num">${t('Share', '占未命中比例')}</th>
              <th>${t('Recommendation', '优化建议')}</th>
            </tr>
          </thead>
          <tbody>${causeRows}</tbody>
        </table>
      </div>
    </div>`
        : ''
    }

    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Daily Cache Hit Rate & Token Throughput', '每日缓存命中率与 Token 吞吐趋势')}</h3>
        <span class="panel-note">${t('Green=Hit Rate (%) · Blue=Cache Read · Gray=Total Tokens', '绿线=命中率(%) · 蓝柱=Cache Read · 灰柱=总Token')}</span>
      </div>
      ${renderDailySvg(ov.daily_series)}
    </div>

    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('By Model', '按模型拆分')}</h3>
        <span class="panel-note">${t('Estimated using Pricing tab rates', '费用按「单价配置」估算')}</span>
      </div>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>${t('Model', '模型')}</th>
              <th class="num">${t('Turns', '步数')}</th>
              <th class="num">${t('Hit Rate', '命中率')}</th>
              <th class="num">Cache Read</th>
              <th class="num">New Input</th>
              <th class="num">Output</th>
              <th class="num">${t('Est. Cost', '估算费用')}</th>
              <th class="num">${t('Saved', '缓存节省')}</th>
            </tr>
          </thead>
          <tbody>
            ${modelRows || `<tr><td colspan="8" class="panel-note">${t('No model records', '暂无模型记录')}</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>

    <div class="two-col">
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title">${t('Top Tools & Errors', '高频工具与异常')}</h3>
          <span class="panel-note">Top 10</span>
        </div>
        <div class="bar-list">${toolBars}</div>
      </div>
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title">${t('Subagents & Skill Activations', '子代理与 Skill 触发')}</h3>
          <span class="panel-note">invoke_subagent: ${ov.skill_subagent_stats.subagent_calls}${t('', ' 次')}</span>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;">${skillPills}</div>
      </div>
    </div>
  `;
}

function renderDetailTab(ov: OverviewData): string {
  const canMessage = Boolean(app.getHostCapabilities()?.message);
  const convButtons = ov.conversations.length
    ? ov.conversations
        .map(
          (c) => `
        <button class="conv-item ${c.conversation_id === state.selectedConvId ? 'active' : ''}" data-conv-id="${esc(c.conversation_id)}">
          <div style="min-width:0;">
            <div class="conv-title">${esc(c.title)}</div>
            <div class="conv-sub">${esc(c.primary_model)} · ${c.step_count} ${t('turns', '步')} · ${esc((c.updated_at || '').slice(0, 16).replace('T', ' '))}${c.cache_drop_count > 0 ? ` · <span class="text-danger">${c.cache_drop_count} ${t('cache drops', '次缓存回落')}</span>` : ''}</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
            <span class="tag ${hitTagClass(c.cache_hit_rate)}">${fmtPct(c.cache_hit_rate)}</span>
            <span class="panel-note">${fmtUsd(c.actual_cost)}</span>
          </div>
        </button>
      `
        )
        .join('')
    : `<div class="panel-note">${t('No session logs found', '暂无会话日志')}</div>`;

  const d = state.detail;
  const stepRows = d?.steps?.length
    ? d.steps
        .map(
          (s) => `
        <tr>
          <td>#${s.planner_turn}</td>
          <td><code>${esc(s.model)}</code></td>
          <td class="num">
            <span class="tag ${hitTagClass(s.cache_hit_rate)}">${fmtPct(s.cache_hit_rate)}</span>
            ${dropReasonBadge(s)}
          </td>
          <td class="num">${fmtTokens(s.cache_read_tokens)}</td>
          <td class="num">${fmtTokens(s.input_tokens)}</td>
          <td class="num">${fmtTokens(s.output_tokens)}</td>
          <td class="num">${fmtUsd(s.actual_cost)}</td>
          <td>${s.tools.length ? esc(s.tools.join(', ')) : '<span class="panel-note">-</span>'}${(s.tool_errors ?? 0) > 0 ? ` <span class="tag tag-bad">${s.tool_errors}${t(' err', '错')}</span>` : ''}</td>
          <td class="num">${s.duration_sec.toFixed(1)}s</td>
        </tr>
      `
        )
        .join('')
    : `<tr><td colspan="9" class="panel-note">${t('Select a session above to inspect turn-by-turn metrics', '请选择上方会话查看每一步明细')}</td></tr>`;

  return `
    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Select Session', '选择会话')} (${ov.conversations.length})</h3>
        ${canMessage && d?.steps?.length ? `<button class="btn btn-primary" id="btn-send-advice">${t('Send Diagnosis to Chat', '向当前对话发送优化建议')}</button>` : ''}
      </div>
      <div class="conv-list">${convButtons}</div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Per-Turn Cache Hit Rate & Context Growth', '单会话逐步缓存命中率 & 上下文增长')}</h3>
        <span class="panel-note">${t('Green=Hit Rate · Red=Cache Drop · Blue=Context Size', '绿线=命中率 · 红点=缓存回落 · 蓝影=上下文体量')}</span>
      </div>
      ${d?.steps ? renderStepSvg(d.steps) : `<div class="panel-note">${t('No data', '暂无数据')}</div>`}
    </div>

    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Turn Details', '步骤明细')}</h3>
        <span class="panel-note">${d?.title ? esc(d.title) : ''}</span>
      </div>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>${t('Turn', '轮次')}</th>
              <th>${t('Model', '模型')}</th>
              <th class="num">${t('Hit Rate', '命中率')}</th>
              <th class="num">Cache Read</th>
              <th class="num">New Input</th>
              <th class="num">Output</th>
              <th class="num">${t('Est. Cost', '估算费用')}</th>
              <th>${t('Tools', '调用工具')}</th>
              <th class="num">${t('Duration', '耗时')}</th>
            </tr>
          </thead>
          <tbody>${stepRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function renderPricingTab(): string {
  const entries = Object.entries(state.pricing);
  const rows = entries
    .map(
      ([model, p]) => `
      <tr data-pricing-row="${esc(model)}">
        <td><code>${esc(model)}</code></td>
        <td class="num"><input type="number" step="0.0001" min="0" data-field="input" value="${p.input}" style="width:92px;text-align:right;"></td>
        <td class="num"><input type="number" step="0.0001" min="0" data-field="cache_read" value="${p.cache_read}" style="width:92px;text-align:right;"></td>
        <td class="num"><input type="number" step="0.0001" min="0" data-field="output" value="${p.output}" style="width:92px;text-align:right;"></td>
        <td class="num">${model === 'default' ? `<span class="panel-note">${t('Fallback', '兜底')}</span>` : `<button class="btn" data-remove-model="${esc(model)}">${t('Remove', '删除')}</button>`}</td>
      </tr>
    `
    )
    .join('');

  return `
    <div class="panel">
      <div class="panel-header">
        <h3 class="panel-title">${t('Model Token Pricing (USD / 1M tokens)', '模型 Token 单价配置 (USD / 1M tokens)')}</h3>
        <div style="display:flex;gap:8px;">
          <button class="btn" id="btn-reset-pricing">${t('Reset Defaults', '恢复默认')}</button>
          <button class="btn btn-primary" id="btn-save-pricing">${t('Save & Recalculate', '保存并重算')}</button>
        </div>
      </div>
      <p class="panel-note" style="margin-top:0;">${t('Matches exact model name or longest prefix; unmatched models fall back to', '按模型名称精确匹配或最长前缀匹配；未匹配到的模型使用')} <code>default</code>.</p>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>${t('Model Prefix / Name', '模型前缀 / 名称')}</th>
              <th class="num">Input ($/1M)</th>
              <th class="num">Cache Read ($/1M)</th>
              <th class="num">Output ($/1M)</th>
              <th class="num">${t('Action', '操作')}</th>
            </tr>
          </thead>
          <tbody id="pricing-tbody">${rows}</tbody>
        </table>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;align-items:center;">
        <input type="text" id="new-model-key" placeholder="${t('Add model prefix, e.g. gemini-4', '新增模型前缀，如 gemini-4')}" style="min-width:200px;" />
        <button class="btn" id="btn-add-model">${t('Add Row', '添加模型行')}</button>
      </div>
    </div>
  `;
}

function render() {
  const root = document.getElementById('app');
  if (!root) return;

  if (!state.overview) {
    root.innerHTML = `<div class="loading-state">${t('Loading local session telemetry...', '正在加载本地会话遥测数据...')}</div>`;
    return;
  }

  const ov = state.overview;
  const modelOptions = [
    `<option value="all" ${state.modelFilter === 'all' ? 'selected' : ''}>${t('All Models', '全部模型')}</option>`,
    ...ov.available_models.map(
      (m) => `<option value="${esc(m)}" ${state.modelFilter === m ? 'selected' : ''}>${esc(m)}</option>`
    ),
  ].join('');

  let bodyHtml = '';
  if (state.tab === 'overview') bodyHtml = renderOverviewTab(ov);
  else if (state.tab === 'detail') bodyHtml = renderDetailTab(ov);
  else bodyHtml = renderPricingTab();

  root.innerHTML = `
    <div class="hud-shell">
      <div class="hud-header">
        <div class="hud-title-group">
          <h2 class="hud-title">Telemetry HUD</h2>
          <span class="hud-badge">${t('Local Read-Only', '本地只读')}</span>
          ${state.loading ? `<span class="panel-note">${t('Updating...', '更新中...')}</span>` : ''}
        </div>
        <div class="hud-controls">
          <div class="pill-group">
            ${[
              [7, t('7d', '7天')],
              [14, t('14d', '14天')],
              [30, t('30d', '30天')],
              [0, t('All', '全部')],
            ]
              .map(
                ([d, label]) =>
                  `<button class="pill-btn ${state.days === d ? 'active' : ''}" data-days="${d}">${label}</button>`
              )
              .join('')}
          </div>
          <select id="model-filter">${modelOptions}</select>
          <div class="pill-group">
            <button class="pill-btn ${state.lang === 'en' ? 'active' : ''}" data-lang="en">EN</button>
            <button class="pill-btn ${state.lang === 'zh' ? 'active' : ''}" data-lang="zh">中文</button>
          </div>
          <button class="btn" id="btn-refresh">${t('Refresh', '刷新')}</button>
        </div>
      </div>

      ${state.banner ? `<div class="status-banner">${esc(state.banner)}</div>` : ''}

      <div class="tab-bar">
        <button class="tab-btn ${state.tab === 'overview' ? 'active' : ''}" data-tab="overview">${t('Overview', '总览')}</button>
        <button class="tab-btn ${state.tab === 'detail' ? 'active' : ''}" data-tab="detail">${t('Session Detail', '会话明细')}</button>
        <button class="tab-btn ${state.tab === 'pricing' ? 'active' : ''}" data-tab="pricing">${t('Pricing', '单价配置')}</button>
      </div>

      ${bodyHtml}
    </div>
  `;

  bindEvents();
}

function collectPricingFromDom(): PricingMap {
  const next: PricingMap = {};
  document.querySelectorAll<HTMLTableRowElement>('#pricing-tbody tr[data-pricing-row]').forEach((tr) => {
    const key = tr.dataset.pricingRow;
    if (!key) return;
    const inp = Number(tr.querySelector<HTMLInputElement>('input[data-field="input"]')?.value ?? 0);
    const cr = Number(tr.querySelector<HTMLInputElement>('input[data-field="cache_read"]')?.value ?? 0);
    const out = Number(tr.querySelector<HTMLInputElement>('input[data-field="output"]')?.value ?? 0);
    next[key] = {
      input: Number.isFinite(inp) ? Math.max(0, inp) : 0,
      cache_read: Number.isFinite(cr) ? Math.max(0, cr) : 0,
      output: Number.isFinite(out) ? Math.max(0, out) : 0,
    };
  });
  return next;
}

function bindEvents() {
  document.querySelectorAll<HTMLButtonElement>('[data-days]').forEach((btn) => {
    btn.onclick = () => {
      state.days = Number(btn.dataset.days ?? 14);
      void refreshOverview();
    };
  });

  document.querySelectorAll<HTMLButtonElement>('[data-lang]').forEach((btn) => {
    btn.onclick = () => {
      state.lang = (btn.dataset.lang as Lang) || 'en';
      render();
    };
  });

  const modelSel = document.getElementById('model-filter') as HTMLSelectElement | null;
  if (modelSel) {
    modelSel.onchange = () => {
      state.modelFilter = modelSel.value || 'all';
      void refreshOverview();
    };
  }

  const refreshBtn = document.getElementById('btn-refresh');
  if (refreshBtn) {
    refreshBtn.onclick = () => void refreshOverview();
  }

  document.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
    btn.onclick = () => {
      const next = btn.dataset.tab as typeof state.tab;
      state.tab = next;
      if (next === 'detail' && state.selectedConvId && !state.detail) {
        void selectConversation(state.selectedConvId);
      } else {
        render();
      }
    };
  });

  document.querySelectorAll<HTMLButtonElement>('[data-conv-id]').forEach((btn) => {
    btn.onclick = () => {
      const id = btn.dataset.convId;
      if (id) void selectConversation(id);
    };
  });

  const adviceBtn = document.getElementById('btn-send-advice');
  if (adviceBtn && state.detail?.steps?.length) {
    adviceBtn.onclick = async () => {
      const d = state.detail!;
      const drops = d.steps.filter((s) => s.cache_drop);
      const swCount = drops.filter((s) => s.cache_drop_reason === 'model_switch').length;
      const ttlCount = drops.filter((s) => s.cache_drop_reason === 'ttl_expired').length;
      const spikeCount = drops.filter((s) => s.cache_drop_reason === 'context_spike').length;
      const dropRounds = drops.map((s) => `#${s.planner_turn}`);
      const msg = state.lang === 'zh'
        ? `[Telemetry HUD 诊断] 会话缓存命中率 ${fmtPct(d.cache_hit_rate ?? 0)}，估算费用 ${fmtUsd(d.actual_cost ?? 0)}（已省 ${fmtUsd(d.cache_savings ?? 0)}）。` +
          (drops.length
            ? `检测到 ${drops.length} 次缓存回落（轮次 ${dropRounds.join('、')}：切模型 ${swCount} 次、超时过期 ${ttlCount} 次、大输入 ${spikeCount} 次），建议减少长上下文切模型或使用 /compact。`
            : '缓存整体稳定，无明显回落。')
        : `[Telemetry HUD Diagnosis] Session cache hit rate: ${fmtPct(d.cache_hit_rate ?? 0)}, est. cost: ${fmtUsd(d.actual_cost ?? 0)} (saved ${fmtUsd(d.cache_savings ?? 0)}). ` +
          (drops.length
            ? `Detected ${drops.length} cache drops (turns ${dropRounds.join(', ')}: ${swCount} model switches, ${ttlCount} TTL expirations, ${spikeCount} context spikes). Consider avoiding mid-session model switches or running /compact.`
            : 'Cache remained stable with no significant drops.');
      await app.sendMessage({ role: 'user', content: [{ type: 'text', text: msg }] });
      setBanner(t('Diagnosis sent to current chat', '已发送诊断摘要到当前对话'));
    };
  }

  const savePricingBtn = document.getElementById('btn-save-pricing');
  if (savePricingBtn) {
    savePricingBtn.onclick = () => void savePricingState(collectPricingFromDom());
  }

  const resetPricingBtn = document.getElementById('btn-reset-pricing');
  if (resetPricingBtn && Object.keys(state.defaultPricing).length > 0) {
    resetPricingBtn.onclick = () => void savePricingState(state.defaultPricing);
  }

  const addModelBtn = document.getElementById('btn-add-model');
  if (addModelBtn) {
    addModelBtn.onclick = () => {
      const inputEl = document.getElementById('new-model-key') as HTMLInputElement | null;
      const key = inputEl?.value.trim();
      if (!key) return;
      const current = collectPricingFromDom();
      if (!current[key]) {
        current[key] = { input: 1.0, cache_read: 0.1, output: 4.0 };
      }
      state.pricing = current;
      render();
    };
  }

  document.querySelectorAll<HTMLButtonElement>('[data-remove-model]').forEach((btn) => {
    btn.onclick = () => {
      const key = btn.dataset.removeModel;
      if (!key || key === 'default') return;
      const current = collectPricingFromDom();
      delete current[key];
      state.pricing = current;
      render();
    };
  });
}

// Register handlers BEFORE connect() so initial tool result is never missed.
app.ontoolinput = () => {
  state.loading = true;
  render();
};

app.ontoolresult = (result) => {
  state.loading = false;
  const sc = result.structuredContent as
    | {
        overview?: OverviewData;
        selected_conversation_id?: string;
        selected_detail?: ConversationDetail;
        pricing?: PricingMap;
      }
    | undefined;
  if (sc?.overview) {
    state.overview = sc.overview;
    state.selectedConvId = sc.selected_conversation_id ?? sc.overview.conversations[0]?.conversation_id ?? null;
    state.detail = sc.selected_detail ?? null;
  }
  if (sc?.pricing) {
    state.pricing = sc.pricing;
  }
  render();
};

app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init() {
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  await loadPricingState();
  if (!state.overview) {
    await refreshOverview();
  }
}

void init();
